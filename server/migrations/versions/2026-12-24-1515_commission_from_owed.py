"""Record the portion of each service commission paid from owed USDT."""

import sqlalchemy as sa
from alembic import op

revision = "c1c06cbf3b12"
down_revision = "b9209a813ea1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column(
            "commission_from_owed",
            sa.Numeric(24, 6),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_check_constraint(
        "ck_transaction_commission_from_owed",
        "transactions",
        "commission_from_owed >= 0 AND commission_from_owed < 'Infinity'",
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM transactions WHERE commission_from_owed > 0)"
        )
    ):
        raise RuntimeError(
            "Cannot discard recorded commission payments from owed balances"
        )
    op.drop_column("transactions", "commission_from_owed")
