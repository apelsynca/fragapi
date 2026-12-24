"""
One-off migration of the wallet and of user balances from GRAM to USDT.

Recovery: use `recovery --rate ...` instead of `run` or `finalize`. This mode
never swaps funds. It defaults to a read-only preview. See BALANCE_RECOVERY.md.

Normal migration:
1. Swaps the wallet's GRAM (minus `WALLET_TON_GAS_RESERVE`) to USDT via STON.fi.
2. Waits for the USDT to arrive and measures how much STON.fi actually gave.
3. Multiplies every user balance by that rate (USDT per 1 GRAM) and records it.

Until step 3 is committed, purchases and new deposits are refused (503),
since balances are still GRAM valued.

    uv run python -m scripts.migrate_balances_to_usdt run --dry-run
    uv run python -m scripts.migrate_balances_to_usdt run

If the USDT does not show up in time, nothing is written to the database;
check the swap on chain and finish it with the printed `finalize` command.
"""

import asyncio
import csv
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import typer
from sqlalchemy import func, select, text
from ton_core import Address, to_amount

from src.balance_migration.service import balance_migration
from src.balance_recovery.service import RecoveryPlan, apply_recovery, preview_recovery
from src.config import settings
from src.exceptions import FragError
from src.kit.database.postgres import create_async_sessionmaker
from src.kit.jetton import from_usdt_units
from src.models import User
from src.postgres import create_async_engine
from src.stonfi.client import stonfi_client
from src.stonfi.settlement import validate_quote
from src.stonfi.swap import PTON_V2_TON_TRANSFER_GAS, build_ton_to_jetton_swap
from src.wallet.manager import WalletManager
from src.wallet.send_gate import WalletSendGate, create_wallet_send_redis
from src.wallet.sender import send_wallet_message
from src.wallet.ton import create_wallet
from src.wallet.ton import toncenter as toncenter_client

cli = typer.Typer()

SWAP_DEADLINE = 15 * 60  # seconds
ARRIVAL_TIMEOUT = 5 * 60  # seconds
ARRIVAL_POLL_INTERVAL = 5  # seconds


def _read_verified(path: Path) -> dict[int, Decimal]:
    balances: dict[int, Decimal] = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        if next(reader, None) != ["user_id", "balance_ton"]:
            raise ValueError("Expected CSV header: user_id,balance_ton")
        for row in reader:
            try:
                raw_id, raw_ton = row
                user_id, ton = int(raw_id), Decimal(raw_ton)
                if user_id in balances or not ton.is_finite() or ton < 0:
                    raise ValueError
            except (ValueError, InvalidOperation):
                raise ValueError(
                    f"Invalid or duplicate verified row {reader.line_num}"
                ) from None
            balances[user_id] = ton
    return balances


@cli.command()
def recovery(
    rate: str = typer.Option(..., help="Approved USDT per GRAM, up to 10 decimals"),
    verified_balances: Path | None = typer.Option(
        None, help="Reconciled user_id,balance_ton CSV"
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Commit recovery instead of previewing"
    ),
    expected_owed: str | None = typer.Option(
        None, help="Exact USDT total confirmed from preview"
    ),
) -> None:
    """Move GRAM into owed USDT, with no wallet action. Default: read-only preview."""
    if apply and (verified_balances is None or expected_owed is None):
        raise typer.BadParameter(
            "--apply requires --verified-balances and --expected-owed"
        )
    if not apply and expected_owed is not None:
        raise typer.BadParameter("--expected-owed is only used with --apply")
    try:
        verified = _read_verified(verified_balances) if verified_balances else None
        plan = asyncio.run(
            _recovery(
                Decimal(rate),
                verified,
                Decimal(expected_owed) if expected_owed is not None else None,
            )
        )
    except (ValueError, InvalidOperation, FragError, OSError, csv.Error) as exc:
        typer.echo(f"Recovery refused: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo("RECOVERY COMMITTED" if apply else "DRY RUN — no changes")
    typer.echo(
        "Verified CSV matched"
        if verified is not None
        else "UNVERIFIED — no CSV supplied"
    )
    typer.echo(f"Users: {plan.users}; positive balances: {plan.affected}")
    typer.echo(f"Original total: {plan.total_ton:f} GRAM")
    typer.echo(f"Rate: {plan.rate:f} USDT per GRAM")
    typer.echo(f"Outstanding: {plan.total_owed:.6f} USDT (rounded up per user)")
    typer.echo("Spendable immediately after cutover: 0 USDT. No on-chain swap.")


async def _recovery(
    rate: Decimal, verified: dict[int, Decimal] | None, expected_owed: Decimal | None
) -> RecoveryPlan:
    engine = create_async_engine("script")
    try:
        async with create_async_sessionmaker(engine)() as session:
            if expected_owed is None:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                return await preview_recovery(session, rate, verified)
            if not verified:
                raise ValueError("Verified balances are required")
            plan = await apply_recovery(
                session, rate=rate, verified=verified, expected_owed=expected_owed
            )
            await session.commit()
            return plan
    finally:
        await engine.dispose()


@cli.command()
def run(
    dry_run: bool = typer.Option(False, help="Only show what would happen"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask to confirm"),
) -> None:
    asyncio.run(_run(dry_run=dry_run, yes=yes))


@cli.command()
def finalize(
    ton_nano_swapped: int = typer.Option(...),
    usdt_units_received: int = typer.Option(...),
    swap_message_hash: str | None = typer.Option(None),
) -> None:
    """Apply the balance conversion for a swap that was checked manually."""
    asyncio.run(
        _apply(
            ton_nano_swapped=ton_nano_swapped,
            usdt_units_received=usdt_units_received,
            swap_message_hash=swap_message_hash,
        )
    )


async def _run(dry_run: bool, yes: bool) -> None:
    sessionmaker = create_async_sessionmaker(create_async_engine("script"))
    async with sessionmaker() as session:
        if await balance_migration.is_migrated(session):
            print("Balances are already migrated to USDT, nothing to do.")
            raise typer.Exit(1)
        users_ton_total = await session.scalar(select(func.sum(User.balance))) or 0

    await toncenter_client.connect()
    try:
        wallet_manager = WalletManager(wallet=create_wallet())
        swappable = await wallet_manager.get_swappable_ton()

        # The forward gas leaves the wallet on top of the offer.
        simulation = await stonfi_client.simulate_ton_to_usdt(swappable)
        offer = swappable - simulation.gas_params.forward_gas - PTON_V2_TON_TRANSFER_GAS
        if offer <= 0:
            print(f"Nothing to swap, swappable GRAM: {to_amount(swappable)}")
            raise typer.Exit(1)
        simulation = await stonfi_client.simulate_ton_to_usdt(offer)

        print(
            f"Users balance total:   {users_ton_total:.4f} GRAM\n"
            f"Gas reserve kept:      {settings.WALLET_TON_GAS_RESERVE} GRAM\n"
            f"Swap offer:            {to_amount(offer)} GRAM\n"
            f"Expected:              {from_usdt_units(simulation.ask_units)} USDT\n"
            f"Minimum (slippage):    {from_usdt_units(simulation.min_ask_units)} USDT\n"
            f"Price impact:          {simulation.price_impact:.4%}\n"
            f"Router:                {simulation.router_address} "
            f"(v{simulation.router.major_version}.{simulation.router.minor_version})"
        )
        if float(to_amount(offer)) < users_ton_total:
            print("WARNING: the swap offer is less than the users balance total!")

        if dry_run:
            return
        validate_quote(simulation, offer)
        if not yes:
            typer.confirm("Swap and migrate balances?", abort=True)

        usdt_before = await wallet_manager.get_usdt_balance()
        swap_message = build_ton_to_jetton_swap(
            simulation,
            wallet_address=Address(settings.TON_ADDRESS),
            deadline=int(time.time()) + SWAP_DEADLINE,
        )

        message_hash: str | None = None

        async def remember_hash(normalized_hash: str) -> None:
            nonlocal message_hash
            message_hash = normalized_hash
            print(f"Swap message hash: {normalized_hash}")

        async with create_wallet_send_redis() as redis:
            await send_wallet_message(
                wallet_manager,
                WalletSendGate(redis, str(settings.TON_ADDRESS)),
                swap_message.to_builder(),
                ton_amount=swap_message.amount,
                on_signed=remember_hash,
            )

        received = await _wait_for_usdt(wallet_manager, usdt_before)
    finally:
        await toncenter_client.close()

    if received is None:
        print(
            "USDT did not arrive in time, the database is untouched.\n"
            "Check the swap on chain, then run:\n"
            "  uv run python -m scripts.migrate_balances_to_usdt finalize "
            f"--ton-nano-swapped {offer} --usdt-units-received <UNITS> "
            f"--swap-message-hash {message_hash}"
        )
        raise typer.Exit(1)

    await _apply(
        ton_nano_swapped=offer,
        usdt_units_received=received,
        swap_message_hash=message_hash,
    )


async def _wait_for_usdt(wallet_manager: WalletManager, before: int) -> int | None:
    deadline = time.monotonic() + ARRIVAL_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(ARRIVAL_POLL_INTERVAL)
        balance = await wallet_manager.get_usdt_balance()
        if balance > before:
            print(f"Received {from_usdt_units(balance - before)} USDT")
            return balance - before
        print("Waiting for USDT...")
    return None


async def _apply(
    ton_nano_swapped: int, usdt_units_received: int, swap_message_hash: str | None
) -> None:
    sessionmaker = create_async_sessionmaker(create_async_engine("script"))
    async with sessionmaker() as session:
        migration = await balance_migration.apply(
            session,
            ton_nano_swapped=ton_nano_swapped,
            usdt_units_received=usdt_units_received,
            swap_message_hash=swap_message_hash,
        )
        await session.commit()

    print(
        f"Migrated {migration.users_count} users at {migration.rate:.6f} USDT per GRAM."
    )


if __name__ == "__main__":
    cli()
