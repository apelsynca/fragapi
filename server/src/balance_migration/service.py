from decimal import Decimal

import structlog
from sqlalchemy import func, select, text, update

from src.exceptions import FragError
from src.logging import Logger
from src.models import BalanceMigration, User
from src.postgres import AsyncSession

log: Logger = structlog.get_logger()


class BalancesNotMigrated(FragError):
    def __init__(self) -> None:
        super().__init__(
            "Balances are being migrated to USDT, please try again a bit later",
            status_code=503,
        )


class BalanceMigrationService:
    async def get(self, session: AsyncSession) -> BalanceMigration | None:
        return await session.scalar(select(BalanceMigration).limit(1))

    async def is_migrated(self, session: AsyncSession) -> bool:
        return await self.get(session) is not None

    async def ensure_migrated(self, session: AsyncSession) -> None:
        """
        User balances are GRAM valued until the migration ran,
        so nothing may spend or top them up as USDT before that.
        """
        if not await self.is_migrated(session):
            raise BalancesNotMigrated()

    async def lock_cutover(self, session: AsyncSession) -> None:
        """Both migration modes take the same locks in the same order."""
        await session.execute(text("LOCK TABLE balance_migrations IN EXCLUSIVE MODE"))
        if await self.is_migrated(session):
            raise FragError("Balances are already migrated to USDT")
        await session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))

    async def apply(
        self,
        session: AsyncSession,
        ton_nano_swapped: int,
        usdt_units_received: int,
        swap_message_hash: str | None,
    ) -> BalanceMigration:
        """Convert every user balance at the rate the wallet swap actually got."""
        if ton_nano_swapped <= 0 or usdt_units_received <= 0:
            raise ValueError("Swapped and received amounts must be positive")

        await self.lock_cutover(session)
        rate = Decimal(usdt_units_received) * 1000 / ton_nano_swapped
        users_count = await session.scalar(select(func.count(User.id))) or 0
        await session.execute(update(User).values(balance=User.balance * rate))

        migration = BalanceMigration(
            ton_nano_swapped=ton_nano_swapped,
            usdt_units_received=usdt_units_received,
            rate=rate,
            swap_message_hash=swap_message_hash,
            users_count=users_count,
        )
        session.add(migration)
        await session.flush()

        log.info(
            "balance_migration.applied",
            rate=rate,
            ton_nano_swapped=ton_nano_swapped,
            usdt_units_received=usdt_units_received,
            users_count=users_count,
        )
        return migration


balance_migration = BalanceMigrationService()
