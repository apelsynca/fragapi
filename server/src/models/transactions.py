from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums import Currency, TransactionReason
from src.kit.database.models import RecordModel

if TYPE_CHECKING:
    from .ton_transactions import TonTransaction
    from .users import User


class Transaction(RecordModel):
    """Dont confuse with TonTransaction model"""

    __tablename__ = "transactions"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user: Mapped["User"] = relationship("User", back_populates="transactions")

    currency: Mapped[Currency] = mapped_column(
        Enum(Currency, native_enum=False), default=Currency.usdt
    )
    amount: Mapped[float]  # Debited from the available balance in `currency`.
    commission_from_owed: Mapped[Decimal] = mapped_column(
        Numeric(24, 6),
        CheckConstraint(
            "commission_from_owed >= 0 AND commission_from_owed < 'Infinity'",
            name="ck_transaction_commission_from_owed",
        ),
        default=Decimal(0),
        server_default="0",
    )
    recipient: Mapped[str]  # later can be nullable
    recipient_username: Mapped[str]  # later can be nullable

    ton_transaction_id: Mapped[UUID] = mapped_column(
        ForeignKey("ton_transactions.id"), unique=True
    )
    ton_transaction: Mapped["TonTransaction"] = relationship(
        back_populates="transaction"
    )

    reason: Mapped[TransactionReason] = mapped_column(
        Enum(TransactionReason, native_enum=False)
    )

    stars_amount: Mapped[int | None]
    premium_months: Mapped[int | None]

    outgoing_message_hash: Mapped[str | None]
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
