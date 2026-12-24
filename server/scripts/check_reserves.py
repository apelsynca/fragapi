"""Read-only deployment check against independently reconciled wallet funds."""

import argparse
import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select, text

from src.balance_migration.service import balance_migration
from src.config import settings
from src.enums import Currency
from src.kit.database.postgres import create_async_sessionmaker
from src.models import Deposit, TonTransaction, Transaction, User
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession, create_async_engine


@dataclass(frozen=True)
class Coverage:
    available: Decimal
    owed: Decimal
    unresolved_purchases: int
    conversions: int
    unverified_credits: int

    def blockers(self, usdt: Decimal, ton: Decimal, restore: Decimal) -> list[str]:
        problems = []
        if self.unresolved_purchases or self.conversions:
            problems.append("Reconcile outstanding payments and conversions first")
        if self.unverified_credits:
            problems.append(
                "Reconcile previously credited GRAM conversions without receipts"
            )
        if usdt < self.available + restore:
            problems.append("Insufficient unencumbered USDT")
        if restore > self.owed:
            problems.append("Proposed restoration exceeds outstanding liability")
        if ton < Decimal(str(settings.WALLET_TON_GAS_RESERVE)):
            problems.append("Insufficient GRAM gas reserve")
        return problems


async def get_coverage(session: AsyncSession) -> Coverage:
    if not await balance_migration.is_migrated(session):
        raise ValueError("USDT cutover has not completed")
    available, owed, invalid = (
        await session.execute(
            select(
                func.coalesce(func.sum(User.balance), 0),
                func.coalesce(func.sum(User.owed_balance), 0),
                func.count().filter(or_(User.balance < 0, User.owed_balance < 0)),
            )
        )
    ).one()
    if invalid or not available.is_finite() or not owed.is_finite():
        raise ValueError("Invalid account balance; investigate before reopening")
    unresolved = await session.scalar(
        select(func.count())
        .select_from(Transaction)
        .join(TonTransaction, TonTransaction.id == Transaction.ton_transaction_id)
        .where(
            Transaction.currency == Currency.usdt,
            or_(
                Transaction.sent_at.is_(None),
                Transaction.outgoing_message_hash.is_(None),
                TonTransaction.hash.is_(None),
                TonTransaction.hash == Transaction.outgoing_message_hash,
            ),
        )
    )
    converting = await session.scalar(
        select(func.count())
        .select_from(Deposit)
        .where(Deposit.status == DepositStatus.converting)
    )
    unverified = await session.scalar(
        select(func.count())
        .select_from(Deposit)
        .where(
            Deposit.currency == Currency.ton,
            Deposit.status == DepositStatus.completed,
            Deposit.credited_amount.is_not(None),
            Deposit.swap_receipt_hash.is_(None),
        )
    )
    return Coverage(available, owed, unresolved, converting, unverified)


async def read_snapshot() -> Coverage:
    engine = create_async_engine("script")
    try:
        async with create_async_sessionmaker(engine)() as session:
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            return await get_coverage(session)
    finally:
        await engine.dispose()


def amount(value: str) -> Decimal:
    try:
        result = Decimal(value)
        if (
            result.is_finite()
            and 0 <= result < 10**18
            and result == result.quantize(Decimal("0.000000001"))
        ):
            return result
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError(
        "Expected a non-negative finite wallet amount (up to 9 decimals)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--free-usdt",
        type=amount,
        required=True,
        help="Verified USDT after all external commitments",
    )
    parser.add_argument(
        "--free-ton", type=amount, required=True, help="Verified GRAM available for gas"
    )
    parser.add_argument(
        "--restore-usdt",
        type=amount,
        default=Decimal(0),
        help="Proposed additional restoration",
    )
    args = parser.parse_args()
    if args.restore_usdt != args.restore_usdt.quantize(
        Decimal("0.000001")
    ) or args.free_usdt != args.free_usdt.quantize(Decimal("0.000001")):
        parser.error("USDT supports at most six decimals")
    try:
        coverage = asyncio.run(read_snapshot())
    except ValueError as exc:
        print("BLOCKED:", exc)
        return 1
    print(f"Spendable: {coverage.available} USDT; owed: {coverage.owed} USDT")
    print(
        f"Unresolved USDT purchases: {coverage.unresolved_purchases}; converting deposits: {coverage.conversions}; credits without receipts: {coverage.unverified_credits}"
    )
    print(
        f"Free USDT less spendable balances and proposed restoration: {args.free_usdt - coverage.available - args.restore_usdt}"
    )
    problems = coverage.blockers(args.free_usdt, args.free_ton, args.restore_usdt)
    for problem in problems:
        print("BLOCKED:", problem)
    if not problems:
        print(
            "Snapshot covered by supplied figures. Wallet balances and actual settlement not independently verified by this command."
        )
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
