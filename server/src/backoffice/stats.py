from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import case, func, select

from src.balance_migration.service import balance_migration
from src.enums import Currency
from src.kit.utils import utc_now
from src.models import Deposit, Transaction, User
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession


@dataclass(frozen=True)
class Snapshot:
    as_of: datetime
    today_volume: float
    total_volume: float
    today_deposits: float
    total_deposits: float
    new_users: int
    total_users: int
    total_balance: float
    migration_rate: float | None

    @property
    def currency(self) -> str:
        return "USDT" if self.migration_rate is not None else "GRAM"


def _amount(model: type[Transaction] | type[Deposit], rate: float | None):
    if rate is None:
        return model.amount
    if model is Deposit:
        # Legacy GRAM credits predate the USDT credited_amount field.
        return func.coalesce(Deposit.credited_amount, Deposit.amount * rate)
    return case(
        (Transaction.currency == Currency.ton, Transaction.amount * rate),
        else_=Transaction.amount,
    )


async def get_snapshot(session: AsyncSession) -> Snapshot:
    now = utc_now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)

    migration = await balance_migration.get(session)
    rate = float(migration.rate) if migration else None

    # Match the daily report: all created purchases, but only completed deposits.
    async def totals(model: type[Transaction] | type[Deposit]) -> tuple[float, float]:
        amount = func.sum(_amount(model, rate))
        today = amount.filter(model.created_at >= start, model.created_at < end)
        query = select(func.coalesce(today, 0), func.coalesce(amount, 0))
        if model is Deposit:
            query = query.where(Deposit.status == DepositStatus.completed)
        current, total = (await session.execute(query)).one()
        return current, total

    today_volume, total_volume = await totals(Transaction)
    today_deposits, total_deposits = await totals(Deposit)
    new_users, total_users, total_balance = (
        await session.execute(
            select(
                func.count().filter(User.created_at >= start, User.created_at < end),
                func.count(),
                func.coalesce(func.sum(User.balance), 0),
            ).select_from(User)
        )
    ).one()
    return Snapshot(
        now,
        today_volume,
        total_volume,
        today_deposits,
        total_deposits,
        new_users,
        total_users,
        total_balance,
        rate,
    )


@dataclass(frozen=True)
class DailyActivity:
    date: str
    deposits: float
    deposit_count: int
    volume: float
    purchase_count: int


async def daily_activity(
    session: AsyncSession, stats: Snapshot, days: int
) -> list[DailyActivity]:
    end = stats.as_of.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    start = end - timedelta(days=days)

    async def grouped(model: type[Transaction] | type[Deposit]):
        day = func.date(func.timezone("UTC", model.created_at))
        query = (
            select(day, func.sum(_amount(model, stats.migration_rate)), func.count())
            .where(model.created_at >= start, model.created_at < end)
            .group_by(day)
        )
        if model is Deposit:
            query = query.where(Deposit.status == DepositStatus.completed)
        return {
            key: (amount, count) for key, amount, count in await session.execute(query)
        }

    deposits = await grouped(Deposit)
    purchases = await grouped(Transaction)
    dates = (start.date() + timedelta(days=i) for i in range(days))
    return [
        DailyActivity(
            day.isoformat(), *deposits.get(day, (0, 0)), *purchases.get(day, (0, 0))
        )
        for day in dates
    ]


Ranking = Literal["all", "today", "balance"]
PAGE_SIZE = 20


@dataclass(frozen=True)
class RankedUser:
    rank: int
    user: User


@dataclass(frozen=True)
class UserVolume(RankedUser):
    transactions: int
    volume: float
    share: float


async def rank_users(
    session: AsyncSession, stats: Snapshot, period: Ranking, page: int
) -> list[RankedUser]:
    """Fetch one extra row to detect the next page without a separate count."""
    offset = (page - 1) * PAGE_SIZE
    if period == "balance":
        users = await session.scalars(
            select(User)
            .order_by(User.balance.desc(), User.id)
            .offset(offset)
            .limit(PAGE_SIZE + 1)
        )
        return [RankedUser(rank, user) for rank, user in enumerate(users, offset + 1)]

    total = stats.total_volume
    volume = func.sum(_amount(Transaction, stats.migration_rate)).label("volume")
    grouped = select(
        Transaction.user_id, func.count().label("purchases"), volume
    ).group_by(Transaction.user_id)
    if period == "today":
        start = stats.as_of.replace(hour=0, minute=0, second=0, microsecond=0)
        grouped = grouped.where(
            Transaction.created_at >= start,
            Transaction.created_at < start + timedelta(days=1),
        )
        total = stats.today_volume
    leaders = (
        grouped.order_by(volume.desc(), Transaction.user_id)
        .offset(offset)
        .limit(PAGE_SIZE + 1)
        .subquery()
    )
    rows = await session.execute(
        select(User, leaders.c.purchases, leaders.c.volume)
        .join(leaders, User.id == leaders.c.user_id)
        .order_by(leaders.c.volume.desc(), User.id)
    )
    return [
        UserVolume(rank, user, count, amount, 100 * amount / total if total else 0)
        for rank, (user, count, amount) in enumerate(rows, start=offset + 1)
    ]
