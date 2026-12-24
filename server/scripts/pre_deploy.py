"""Dokploy: upgrade the schema, apply recovery once if a rate is set."""

import asyncio
import re
from decimal import Decimal

import psycopg2
from sqlalchemy import func, select

from scripts.db import _upgrade
from src.balance_migration.service import balance_migration
from src.balance_recovery.service import apply_database_recovery
from src.config import settings
from src.exceptions import FragError
from src.kit.database.postgres import create_async_sessionmaker
from src.models import BalanceSnapshot
from src.postgres import AsyncSession, create_async_engine


def parse_rate(rate: str | None) -> Decimal | None:
    if rate is None:
        return None
    if (
        not rate
        or not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,10})?", rate)
        or Decimal(rate) <= 0
    ):
        raise ValueError(
            "FRAG_RECOVERY_RATE must be positive USDT per GRAM (up to 10 decimals)"
        )
    return Decimal(rate)


async def recover(session: AsyncSession, rate: Decimal) -> str:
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
        if original is None:
            raise ValueError("Missing snapshots for existing recovery. No changes.")
        return f"RECOVERY ALREADY COMMITTED: {previous.users_count} users, original debt {original:f} USDT. No changes."
    plan = await apply_database_recovery(session, rate=rate)
    return (
        f"RECOVERY COMMITTED — spendable balances reset to zero\nUsers: {plan.users}; positive balances: {plan.affected}\n"
        f"Original: {plan.total_ton:f} GRAM; rate: {plan.rate:f} USDT/GRAM\n"
        f"Outstanding: {plan.total_owed:.6f} USDT. No wallet swap."
    )


async def run_recovery(rate: Decimal) -> str:
    engine = create_async_engine("script")
    try:
        async with create_async_sessionmaker(engine).begin() as session:
            return await recover(session, rate)
    finally:
        await engine.dispose()


def main() -> None:
    rate = parse_rate(settings.RECOVERY_RATE)
    # Serialize application replicas across both Alembic and the committed cutover.
    # The separately connected session owns no table locks and closes on errors.
    connection = psycopg2.connect(
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PWD,
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        dbname=settings.POSTGRES_DATABASE,
    )
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_lock(hashtextextended('fragapi:pre_deploy', 0))"
            )
        _upgrade()
        if rate is not None:
            result = asyncio.run(run_recovery(rate))
            print(result, flush=True)
            print(
                "MAINTENANCE: API and workers paused until FRAG_RECOVERY_RATE is removed and services redeployed.",
                flush=True,
            )
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FragError) as error:
        raise SystemExit(f"Recovery deployment blocked: {error}") from None
