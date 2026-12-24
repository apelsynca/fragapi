"""balance recovery

Revision ID: 9ae4163b02d8
Revises: 3f9a6c1d2e7b
Create Date: 2026-12-24 13:07:01.267183

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9ae4163b02d8"
down_revision: str | Sequence[str] | None = "3f9a6c1d2e7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Schema only. The operator must explicitly run the separate cutover."""
    # Use PostgreSQL's round-trippable float text, not its 15-digit numeric cast.
    op.execute("SET LOCAL extra_float_digits = 3")
    op.create_table(
        "balance_snapshots",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("migration_id", sa.Uuid(), nullable=False),
        sa.Column("original_ton", sa.Numeric(), nullable=False),
        sa.Column("initial_owed", sa.Numeric(precision=24, scale=6), nullable=False),
        sa.CheckConstraint(
            "initial_owed >= 0 AND initial_owed < 'Infinity'", name="ck_snapshot_owed"
        ),
        sa.CheckConstraint(
            "original_ton >= 0 AND original_ton < 'Infinity'", name="ck_snapshot_ton"
        ),
        sa.ForeignKeyConstraint(
            ["migration_id"],
            ["balance_migrations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "balance_restorations",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=24, scale=6), nullable=False),
        sa.Column("balance_before", sa.Numeric(), nullable=False),
        sa.Column("balance_after", sa.Numeric(), nullable=False),
        sa.Column("owed_before", sa.Numeric(precision=24, scale=6), nullable=False),
        sa.Column("owed_after", sa.Numeric(precision=24, scale=6), nullable=False),
        sa.Column("restored_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "amount > 0 AND amount < 'Infinity'", name="ck_restoration_amount"
        ),
        sa.CheckConstraint(
            "balance_before + amount = balance_after", name="ck_restoration_balance"
        ),
        sa.CheckConstraint(
            "owed_after >= 0 AND owed_before - amount = owed_after",
            name="ck_restoration_owed",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["balance_snapshots.user_id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        op.f("ix_balance_restorations_user_id"),
        "balance_restorations",
        ["user_id"],
        unique=False,
    )
    op.add_column(
        "balance_migrations",
        sa.Column("recovery", sa.Boolean(), server_default="false", nullable=False),
    )
    op.alter_column(
        "balance_migrations",
        "rate",
        existing_type=sa.DOUBLE_PRECISION(precision=53),
        type_=sa.Numeric(),
        postgresql_using="rate::text::numeric",
        existing_nullable=False,
    )
    op.add_column(
        "users",
        sa.Column(
            "owed_balance",
            sa.Numeric(precision=24, scale=6),
            server_default="0",
            nullable=False,
        ),
    )
    op.alter_column(
        "users",
        "balance",
        existing_type=sa.DOUBLE_PRECISION(precision=53),
        type_=sa.Numeric(),
        postgresql_using="balance::text::numeric",
        server_default="0",
        existing_nullable=False,
    )
    op.create_check_constraint(
        "ck_users_owed_balance",
        "users",
        "owed_balance >= 0 AND owed_balance < 'Infinity'",
    )
    op.execute("""
        CREATE FUNCTION protect_balance_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Balance history is append-only';
        END;
        $$
    """)
    for table in ("balance_snapshots", "balance_restorations", "balance_migrations"):
        op.execute(f"""
            CREATE TRIGGER protect_balance_history
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION protect_balance_history()
        """)


def downgrade() -> None:
    """Never discard a recovery ledger, even after the last restoration."""
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM balance_migrations WHERE recovery)
                OR EXISTS (SELECT FROM balance_snapshots)
                OR EXISTS (SELECT FROM users WHERE owed_balance <> 0) THEN
                RAISE EXCEPTION 'Cannot downgrade after balance recovery';
            END IF;
        END $$
    """)
    for table in ("balance_snapshots", "balance_restorations", "balance_migrations"):
        op.execute(f"DROP TRIGGER protect_balance_history ON {table}")
    op.execute("DROP FUNCTION protect_balance_history()")
    op.drop_constraint("ck_users_owed_balance", "users", type_="check")
    op.alter_column(
        "users",
        "balance",
        existing_type=sa.Numeric(),
        type_=sa.DOUBLE_PRECISION(precision=53),
        server_default=None,
        existing_nullable=False,
    )
    op.drop_column("users", "owed_balance")
    op.alter_column(
        "balance_migrations",
        "rate",
        existing_type=sa.Numeric(),
        type_=sa.DOUBLE_PRECISION(precision=53),
        existing_nullable=False,
    )
    op.drop_column("balance_migrations", "recovery")
    op.drop_index(
        op.f("ix_balance_restorations_user_id"), table_name="balance_restorations"
    )
    op.drop_table("balance_restorations")
    op.drop_table("balance_snapshots")
