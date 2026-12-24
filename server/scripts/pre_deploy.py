"""Dokploy: upgrade the schema, optionally preview or confirm an offline recovery."""

import asyncio
import re
from decimal import Decimal

import psycopg2
from sqlalchemy import func, select, text

from scripts.db import _upgrade
from src.balance_migration.service import balance_migration
from src.balance_recovery.service import (
    LedgerApproval,
    apply_recovery,
    preview_recovery,
)
from src.config import settings
from src.exceptions import FragError
from src.kit.database.postgres import create_async_sessionmaker
from src.models import BalanceSnapshot
from src.postgres import AsyncSession, create_async_engine


def parse_inputs(
    rate: str | None, confirmation: str | None
) -> tuple[Decimal, Decimal | None, LedgerApproval | None]:
    if (
        not rate
        or not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,10})?", rate)
        or Decimal(rate) <= 0
    ):
        raise ValueError(
            "FRAG_RECOVERY_RATE must be positive USDT per GRAM (up to 10 decimals)"
        )
    if confirmation is None:
        return Decimal(rate), None, None
    match = re.fullmatch(r"APPLY:([0-9]{1,38}\.[0-9]{6}):([a-f0-9]{64})", confirmation)
    if not match:
        raise ValueError(
            "Invalid FRAG_RECOVERY_CONFIRM. Use the offline verifier or remove it for preview."
        )
    return Decimal(rate), Decimal(match[1]), LedgerApproval(match[2])


async def recover(
    session: AsyncSession,
    rate: Decimal,
    expected: Decimal | None,
    approval: LedgerApproval | None,
) -> str:
    previous = await balance_migration.get(session)
    if previous:
        if not previous.recovery or previous.rate != rate:
            raise ValueError(
                "Database already converted using a different mode or rate. No changes."
            )
        original = await session.scalar(
            select(func.sum(BalanceSnapshot.initial_owed)).where(
                BalanceSnapshot.migration_id == previous.id
            )
        )
        if original is None or (expected is not None and expected != original):
            raise ValueError(
                "Existing recovery does not match the approved total. No changes."
            )
        return f"RECOVERY ALREADY COMMITTED: {previous.users_count} users, original debt {original:f} USDT. No changes."
    if approval is None or expected is None:
        plan = await preview_recovery(session, rate)
        status = "RECOVERY PREVIEW ONLY (unverified) — no balances changed"
    else:
        plan = await apply_recovery(
            session, rate=rate, verified=approval, expected_owed=expected
        )
        status = "RECOVERY COMMITTED — verified ledger matched, spendable balances reset to zero"
    return (
        f"{status}\nUsers: {plan.users}; positive balances: {plan.affected}\n"
        f"Original: {plan.total_ton:f} GRAM; rate: {plan.rate:f} USDT/GRAM\n"
        f"Outstanding: {plan.total_owed:.6f} USDT. No wallet swap."
    )


async def run_recovery(
    rate: Decimal, expected: Decimal | None, approval: LedgerApproval | None
) -> str:
    engine = create_async_engine("script")
    try:
        async with create_async_sessionmaker(engine).begin() as session:
            if approval is None:
                await session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
            return await recover(session, rate, expected, approval)
    finally:
        await engine.dispose()


def main() -> None:
    options = (
        parse_inputs(settings.RECOVERY_RATE, settings.RECOVERY_CONFIRM)
        if settings.recovery_maintenance
        else None
    )
    # Serialize application replicas across both Alembic and the committed cutover.
    # The separately connected session owns no table locks and closes on errors.
    connection = psycopg2.connect(
        str(settings.get_postgres_dsn("psycopg2")).replace(
            "postgresql+psycopg2://", "postgresql://", 1
        )
    )
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_lock(hashtextextended('fragapi:pre_deploy', 0))"
            )
        _upgrade()
        if options:
            result = asyncio.run(run_recovery(*options))
            print(result, flush=True)
            print(
                "MAINTENANCE: API and workers paused until recovery settings are removed and services redeployed.",
                flush=True,
            )
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FragError) as error:
        raise SystemExit(f"Recovery deployment blocked: {error}") from None
