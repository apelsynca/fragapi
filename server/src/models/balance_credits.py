from datetime import datetime
from decimal import Decimal

from sqlalchemy import TIMESTAMP, CheckConstraint, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from src.kit.database.models import IDModel
from src.kit.utils import utc_now


class BalanceCredit(IDModel):
    """Manual USDT credit. The preview ID doubles as the receipt ID."""

    __tablename__ = "balance_credits"
    __table_args__ = (
        CheckConstraint("amount > 0 AND amount < 'Infinity'", name="ck_credit_amount"),
        CheckConstraint(
            "balance_before + amount = balance_after", name="ck_credit_balance"
        ),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    balance_before: Mapped[Decimal] = mapped_column(Numeric())
    balance_after: Mapped[Decimal] = mapped_column(Numeric())
    credited_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), default=utc_now
    )
