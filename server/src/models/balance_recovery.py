from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import TIMESTAMP, CheckConstraint, ForeignKey, Numeric, UniqueConstraint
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


class RestorationBatch(IDModel):
    """Immutable receipt for a confirmed distribution, keyed by its preview ID."""

    __tablename__ = "restoration_batches"
    __table_args__ = (
        CheckConstraint("mode IN ('budget', 'percent')", name="ck_batch_mode"),
        CheckConstraint(
            "requested > 0 AND requested < 'Infinity' AND (mode <> 'percent' OR requested <= 100)",
            name="ck_batch_request",
        ),
        CheckConstraint(
            "total > 0 AND total <= outstanding AND outstanding < 'Infinity' AND recipients > 0",
            name="ck_batch_total",
        ),
    )

    mode: Mapped[str]
    requested: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    outstanding: Mapped[Decimal] = mapped_column(Numeric())
    total: Mapped[Decimal] = mapped_column(Numeric())
    recipients: Mapped[int]
    restored_by: Mapped[str]
    preview_digest: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), default=utc_now
    )


class BalanceRestoration(IDModel):
    __tablename__ = "balance_restorations"
    __table_args__ = (
        UniqueConstraint("batch_id", "user_id", name="uq_restoration_batch_user"),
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
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("restoration_batches.id"))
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
