from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import TIMESTAMP, CheckConstraint, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from src.kit.database.models import IDModel, Model
from src.kit.utils import utc_now


class BalanceSnapshot(Model):
    """One immutable opening entry per user, including zero balances."""

    __tablename__ = "balance_snapshots"
    __table_args__ = (
        CheckConstraint(
            "original_ton >= 0 AND original_ton < 'Infinity'", name="ck_snapshot_ton"
        ),
        CheckConstraint(
            "initial_owed >= 0 AND initial_owed < 'Infinity'", name="ck_snapshot_owed"
        ),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    migration_id: Mapped[UUID] = mapped_column(ForeignKey("balance_migrations.id"))
    original_ton: Mapped[Decimal] = mapped_column(Numeric())
    initial_owed: Mapped[Decimal] = mapped_column(Numeric(24, 6))


class BalanceRestoration(IDModel):
    __tablename__ = "balance_restorations"
    __table_args__ = (
        CheckConstraint(
            "amount > 0 AND amount < 'Infinity'", name="ck_restoration_amount"
        ),
        CheckConstraint(
            "owed_after >= 0 AND owed_before - amount = owed_after",
            name="ck_restoration_owed",
        ),
        CheckConstraint(
            "balance_before + amount = balance_after", name="ck_restoration_balance"
        ),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("balance_snapshots.user_id"), index=True
    )
    idempotency_key: Mapped[UUID] = mapped_column(unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    balance_before: Mapped[Decimal] = mapped_column(Numeric())
    balance_after: Mapped[Decimal] = mapped_column(Numeric())
    owed_before: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    owed_after: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    restored_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), default=utc_now
    )
