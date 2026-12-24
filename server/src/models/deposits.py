from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import TIMESTAMP, BigInteger, Enum, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums import Currency
from src.kit.database.models import Model, RecordModel
from src.kit.utils import utc_now

if TYPE_CHECKING:
    from .ton_transactions import TonTransaction
    from .users import User


class DepositStatus(StrEnum):
    pending = "pending"
    converting = "converting"  # GRAM received, being swapped to USDT
    failed = "failed"
    completed = "completed"


class Deposit(RecordModel):
    __tablename__ = "deposits"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user: Mapped["User"] = relationship("User", lazy="joined")

    currency: Mapped[Currency] = mapped_column(
        Enum(Currency, native_enum=False), default=Currency.ton
    )
    amount: Mapped[float]  # in `currency`, just as amount (not nano)
    # USDT that was added to the balance (= amount for USDT deposits)
    credited_amount: Mapped[float | None] = mapped_column(default=None)
    # outgoing STON.fi swap of a GRAM deposit
    swap_message_hash: Mapped[str | None] = mapped_column(unique=True, default=None)
    swap_router: Mapped[str | None]
    swap_usdt_wallet: Mapped[str | None]
    swap_min_units: Mapped[int | None] = mapped_column(BigInteger)
    swap_fee_units: Mapped[int | None] = mapped_column(BigInteger)
    swap_receipt_hash: Mapped[str | None] = mapped_column(unique=True)
    swap_received_units: Mapped[int | None] = mapped_column(BigInteger)
    hash: Mapped[str] = mapped_column(unique=True)

    ton_transaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ton_transactions.id"), unique=True
    )
    ton_transaction: Mapped["TonTransaction | None"] = relationship(
        back_populates="deposit", uselist=False
    )

    # not sure about that
    status: Mapped[DepositStatus] = mapped_column(
        Enum(DepositStatus, native_enum=False), default=DepositStatus.pending
    )

    # can add paid_at here


class GramDepositAlert(Model):
    """One pending notification per verified GRAM settlement."""

    __tablename__ = "gram_deposit_alerts"

    deposit_id: Mapped[UUID] = mapped_column(
        ForeignKey("deposits.id"), primary_key=True
    )
    text: Mapped[str] = mapped_column(Text)
    next_attempt_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), default=utc_now
    )
    attempts: Mapped[int] = mapped_column(default=0)
