from sqlalchemy import BigInteger
from sqlalchemy.orm import Mapped, mapped_column

from src.kit.database.models import RecordModel


class BalanceMigration(RecordModel):
    """The one-off TON -> USDT migration of user balances (at most one row)."""

    __tablename__ = "balance_migrations"

    ton_nano_swapped: Mapped[int] = mapped_column(BigInteger)
    usdt_units_received: Mapped[int] = mapped_column(BigInteger)
    rate: Mapped[float]  # USDT per 1 TON, what STON.fi actually gave
    swap_message_hash: Mapped[str | None]
    users_count: Mapped[int]
