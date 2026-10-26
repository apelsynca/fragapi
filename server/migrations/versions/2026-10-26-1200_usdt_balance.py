"""USDT balance: currencies of deposits/transactions and balance migration record.

User balances themselves are converted by `scripts/migrate_balances_to_usdt.py`,
since the rate is what the on-chain STON.fi swap of the wallet actually gives.

Revision ID: 3f9a6c1d2e7b
Revises: b82bdbf80731
"""

import sqlalchemy as sa
from alembic import op

revision = "3f9a6c1d2e7b"
down_revision = "b82bdbf80731"
branch_labels = None
depends_on = None


def upgrade() -> None:
    currency = sa.Enum("ton", "usdt", name="currency", native_enum=False)

    # Everything that happened before is in TON.
    op.add_column(
        "transactions",
        sa.Column("currency", currency, nullable=False, server_default="ton"),
    )
    op.alter_column("transactions", "currency", server_default=None)

    op.add_column(
        "deposits",
        sa.Column("currency", currency, nullable=False, server_default="ton"),
    )
    op.alter_column("deposits", "currency", server_default=None)
    op.add_column("deposits", sa.Column("credited_amount", sa.Float(), nullable=True))
    op.add_column(
        "deposits", sa.Column("swap_message_hash", sa.String(), nullable=True)
    )
    op.execute(
        "UPDATE deposits SET credited_amount = amount WHERE status = 'completed'"
    )
    # "converting" is longer than the previous longest status
    op.alter_column(
        "deposits",
        "status",
        type_=sa.String(length=10),
        existing_type=sa.String(length=9),
        existing_nullable=False,
    )

    op.create_table(
        "balance_migrations",
        sa.Column("ton_nano_swapped", sa.BigInteger(), nullable=False),
        sa.Column("usdt_units_received", sa.BigInteger(), nullable=False),
        sa.Column("rate", sa.Float(), nullable=False),
        sa.Column("swap_message_hash", sa.String(), nullable=True),
        sa.Column("users_count", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("modified_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_balance_migrations_created_at"),
        "balance_migrations",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_balance_migrations_created_at"), table_name="balance_migrations"
    )
    op.drop_table("balance_migrations")
    op.execute("UPDATE deposits SET status = 'pending' WHERE status = 'converting'")
    op.alter_column(
        "deposits",
        "status",
        type_=sa.String(length=9),
        existing_type=sa.String(length=10),
        existing_nullable=False,
    )
    op.drop_column("deposits", "swap_message_hash")
    op.drop_column("deposits", "credited_amount")
    op.drop_column("deposits", "currency")
    op.drop_column("transactions", "currency")
