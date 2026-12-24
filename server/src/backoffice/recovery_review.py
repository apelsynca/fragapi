"""Read-only evidence for an opening debt. Historical rows are not proof of receipt."""

from decimal import Decimal

from sqlalchemy import Numeric, Text, cast, func, select

from src.backoffice.stats import PAGE_SIZE
from src.deposit.address import is_deposit_address
from src.enums import Currency
from src.models import (
    BalanceMigration,
    BalanceRestoration,
    BalanceSnapshot,
    Deposit,
    TonTransaction,
    Transaction,
    User,
)
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession


def _legacy_amount(column):
    # Use the same shortest round-trip float representation as the legacy balance migration.
    return cast(cast(column, Text), Numeric)


async def review_account(session: AsyncSession, user_id: int, page: int) -> dict:
    legacy = (
        Deposit.user_id == user_id,
        Deposit.status == DepositStatus.completed,
        Deposit.currency == Currency.ton,
        Deposit.credited_amount.is_(None),
    )
    credits = select(func.coalesce(func.sum(_legacy_amount(Deposit.amount)), 0)).where(
        *legacy
    )
    debits = select(
        func.coalesce(func.sum(_legacy_amount(Transaction.amount)), 0)
    ).where(Transaction.user_id == user_id, Transaction.currency == Currency.ton)
    restored = select(func.coalesce(func.sum(BalanceRestoration.amount), 0)).where(
        BalanceRestoration.user_id == user_id
    )
    commissions = select(
        func.coalesce(func.sum(Transaction.commission_from_owed), 0)
    ).where(Transaction.user_id == user_id)
    # Read debt and receipts in a single statement, even during concurrent restorations.
    summary = (
        await session.execute(
            select(
                BalanceSnapshot.original_ton,
                BalanceMigration.rate,
                BalanceSnapshot.initial_owed,
                User.owed_balance,
                restored.scalar_subquery().label("restored"),
                commissions.scalar_subquery().label("commissions"),
                credits.scalar_subquery().label("deposits"),
                debits.scalar_subquery().label("purchases"),
            )
            .select_from(BalanceSnapshot)
            .join(BalanceMigration)
            .join(User)
            .where(BalanceSnapshot.user_id == user_id)
        )
    ).one()
    rows = (
        await session.execute(
            select(
                Deposit.id,
                Deposit.created_at,
                _legacy_amount(Deposit.amount).label("amount"),
                TonTransaction.hash,
                TonTransaction.to_address,
                TonTransaction.nano_amount,
            )
            .outerjoin(TonTransaction, Deposit.ton_transaction_id == TonTransaction.id)
            .where(*legacy)
            .order_by(Deposit.amount.desc(), Deposit.id)
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    deposits = []
    for row in rows[:PAGE_SIZE]:
        destination = row.to_address
        deposits.append(
            {
                "row": row,
                "current_wallet": is_deposit_address(destination)
                if destination
                else False,
                "recorded": Decimal(row.nano_amount).scaleb(-9)
                if row.nano_amount is not None
                else None,
            }
        )
    return {
        "summary": summary,
        "gap": summary.original_ton - (summary.deposits - summary.purchases),
        "deposits": deposits,
        "page": page,
        "has_next": len(rows) > PAGE_SIZE,
    }
