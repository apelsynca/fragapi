from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import func, select

from src.kit.utils import utc_now
from src.models import Transaction, User
from src.postgres import AsyncSession


@dataclass(frozen=True)
class Snapshot:
    as_of: datetime
    today_volume: float
    total_volume: float
    new_users: int
    total_users: int


async def get_snapshot(session: AsyncSession) -> Snapshot:
    now = utc_now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)

    # Match the daily admin report: include created purchases even if unsent.
    volume = func.sum(Transaction.amount)
    today_volume, total_volume = (
        await session.execute(
            select(
                func.coalesce(
                    volume.filter(
                        Transaction.created_at >= start, Transaction.created_at < end
                    ),
                    0,
                ),
                func.coalesce(volume, 0),
            )
        )
    ).one()
    new_users, total_users = (
        await session.execute(
            select(
                func.count().filter(User.created_at >= start, User.created_at < end),
                func.count(),
            ).select_from(User)
        )
    ).one()
    return Snapshot(now, today_volume, total_volume, new_users, total_users)


Period = Literal["all", "today"]
PAGE_SIZE = 20


@dataclass(frozen=True)
class UserVolume:
    rank: int
    user: User
    transactions: int
    volume: float
    share: float


async def rank_users(
    session: AsyncSession, stats: Snapshot, period: Period, page: int
) -> list[UserVolume]:
    """Fetch one extra row to detect the next page without a separate count."""
    offset = (page - 1) * PAGE_SIZE
    total = stats.total_volume
    volume = func.sum(Transaction.amount).label("volume")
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
