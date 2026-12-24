"""
One-off migration of the wallet and of user balances from TON to USDT.

1. Swaps the wallet's TON (minus `WALLET_TON_GAS_RESERVE`) to USDT via STON.fi.
2. Waits for the USDT to arrive and measures how much STON.fi actually gave.
3. Multiplies every user balance by that rate (USDT per 1 TON) and records it.

Until step 3 is committed, purchases and new deposits are refused (503),
since balances are still TON valued.

    uv run python -m scripts.migrate_balances_to_usdt run --dry-run
    uv run python -m scripts.migrate_balances_to_usdt run

If the USDT does not show up in time, nothing is written to the database;
check the swap on chain and finish it with the printed `finalize` command.
"""

import asyncio
import time

import typer
from sqlalchemy import func, select
from ton_core import Address, to_amount

from src.balance_migration.service import balance_migration
from src.config import settings
from src.kit.database.postgres import create_async_sessionmaker
from src.kit.jetton import from_usdt_units
from src.models import User
from src.postgres import create_async_engine
from src.stonfi.client import stonfi_client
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
            print(f"Nothing to swap, swappable TON: {to_amount(swappable)}")
            raise typer.Exit(1)
        simulation = await stonfi_client.simulate_ton_to_usdt(offer)

        print(
            f"Users balance total:   {users_ton_total:.4f} TON\n"
            f"Gas reserve kept:      {settings.WALLET_TON_GAS_RESERVE} TON\n"
            f"Swap offer:            {to_amount(offer)} TON\n"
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
        f"Migrated {migration.users_count} users at {migration.rate:.6f} USDT per TON."
    )


if __name__ == "__main__":
    cli()
