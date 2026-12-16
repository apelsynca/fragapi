from dataclasses import dataclass
from datetime import datetime, timedelta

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
