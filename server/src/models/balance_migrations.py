from decimal import Decimal

from sqlalchemy import BigInteger, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from src.kit.database.models import RecordModel


class BalanceMigration(RecordModel):
    """The one-off GRAM -> USDT migration of user balances (at most one row)."""

    __tablename__ = "balance_migrations"

    ton_nano_swapped: Mapped[int] = mapped_column(BigInteger)
    usdt_units_received: Mapped[int] = mapped_column(BigInteger)
    rate: Mapped[Decimal] = mapped_column(Numeric())  # USDT per GRAM
    recovery: Mapped[bool] = mapped_column(default=False, server_default="false")
    swap_message_hash: Mapped[str | None]
    users_count: Mapped[int]
