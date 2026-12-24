"""Link individual credits to immutable bulk recovery receipts."""

import sqlalchemy as sa
from alembic import op

revision = "b9209a813ea1"
down_revision = "8c41cf71a412"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "restoration_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("requested", sa.Numeric(24, 6), nullable=False),
        sa.Column("outstanding", sa.Numeric(), nullable=False),
        sa.Column("total", sa.Numeric(), nullable=False),
        sa.Column("recipients", sa.Integer(), nullable=False),
        sa.Column("restored_by", sa.String(), nullable=False),
        sa.Column("preview_digest", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('budget', 'percent')", name="ck_batch_mode"),
        sa.CheckConstraint(
            "requested > 0 AND requested < 'Infinity' AND (mode <> 'percent' OR requested <= 100)",
            name="ck_batch_request",
        ),
        sa.CheckConstraint(
            "total > 0 AND total <= outstanding AND outstanding < 'Infinity' AND recipients > 0",
            name="ck_batch_total",
        ),
    )
    op.execute("""CREATE TRIGGER protect_balance_history
        BEFORE UPDATE OR DELETE OR TRUNCATE ON restoration_batches
        FOR EACH STATEMENT EXECUTE FUNCTION protect_balance_history()""")
    op.add_column(
        "balance_restorations",
        sa.Column(
            "batch_id",
            sa.Uuid(),
            sa.ForeignKey("restoration_batches.id"),
            nullable=True,
        ),
    )
    op.create_unique_constraint(
        "uq_restoration_batch_user", "balance_restorations", ["batch_id", "user_id"]
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM restoration_batches)")):
        raise RuntimeError("Cannot erase confirmed restoration batches")
    op.drop_constraint(
        "uq_restoration_batch_user", "balance_restorations", type_="unique"
    )
    op.drop_column("balance_restorations", "batch_id")
    op.drop_table("restoration_batches")
