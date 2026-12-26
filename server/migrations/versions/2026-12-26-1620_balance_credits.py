"""Record manual USDT credits separately from deposits and restorations."""

import sqlalchemy as sa
from alembic import op

revision = "dc58332169ea"
down_revision = "7c091f4c136a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "balance_credits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("amount", sa.Numeric(24, 6), nullable=False),
        sa.Column("balance_before", sa.Numeric(), nullable=False),
        sa.Column("balance_after", sa.Numeric(), nullable=False),
        sa.Column("credited_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "amount > 0 AND amount < 'Infinity'", name="ck_credit_amount"
        ),
        sa.CheckConstraint(
            "balance_before + amount = balance_after", name="ck_credit_balance"
        ),
    )
    op.execute("""CREATE TRIGGER protect_balance_history
        BEFORE UPDATE OR DELETE OR TRUNCATE ON balance_credits
        FOR EACH STATEMENT EXECUTE FUNCTION protect_balance_history()""")


def downgrade() -> None:
    op.drop_table("balance_credits")
