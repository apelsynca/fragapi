"""Keep pending GRAM settlement alerts until Telegram accepts them."""

import sqlalchemy as sa
from alembic import op

revision = "7c091f4c136a"
down_revision = "c1c06cbf3b12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Historical deposits have no delivery records; do not replay them.
    op.create_table(
        "gram_deposit_alerts",
        sa.Column(
            "deposit_id", sa.Uuid(), sa.ForeignKey("deposits.id"), primary_key=True
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("next_attempt_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM gram_deposit_alerts)")):
        raise RuntimeError("Cannot discard pending GRAM deposit alerts")
    op.drop_table("gram_deposit_alerts")
