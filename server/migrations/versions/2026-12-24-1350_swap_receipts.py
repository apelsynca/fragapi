"""Persist signed swap terms and verified USDT receipts."""

import sqlalchemy as sa
from alembic import op

revision = "8c41cf71a412"
down_revision = "9ae4163b02d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("swap_router", "swap_usdt_wallet", "swap_receipt_hash"):
        op.add_column("deposits", sa.Column(name, sa.String(), nullable=True))
    for name in ("swap_min_units", "swap_fee_units", "swap_received_units"):
        op.add_column("deposits", sa.Column(name, sa.BigInteger(), nullable=True))
    for name in ("swap_message_hash", "swap_receipt_hash"):
        op.create_unique_constraint(f"uq_deposits_{name}", "deposits", [name])


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM deposits WHERE swap_min_units IS NOT NULL)"
        )
    ):
        raise RuntimeError("Cannot discard signed swap terms or receipt history")
    for name in ("swap_message_hash", "swap_receipt_hash"):
        op.drop_constraint(f"uq_deposits_{name}", "deposits", type_="unique")
    for name in (
        "swap_router",
        "swap_usdt_wallet",
        "swap_receipt_hash",
        "swap_min_units",
        "swap_fee_units",
        "swap_received_units",
    ):
        op.drop_column("deposits", name)
