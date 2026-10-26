import pytest
from ton_core import to_nano

from src.balance_migration.service import BalancesNotMigrated
from src.balance_migration.service import balance_migration as service
from src.exceptions import FragError
from src.postgres import AsyncSession
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_user


@pytest.mark.asyncio
async def test_apply_converts_balances_at_received_rate(
    save_fixture: SaveFixture, session: AsyncSession
) -> None:
    user = await create_user(save_fixture)
    user.balance = 10
    other = await create_user(save_fixture)
    other.balance = 0.5
    await session.flush()

    migration = await service.apply(
        session,
        ton_nano_swapped=to_nano(200),
        usdt_units_received=250_000_000,  # 250 USDT
        swap_message_hash="hash",
    )

    await session.refresh(user)
    await session.refresh(other)
    assert migration.rate == pytest.approx(1.25)
    assert migration.users_count == 2
    assert user.balance == pytest.approx(12.5)
    assert other.balance == pytest.approx(0.625)
    assert await service.is_migrated(session)


@pytest.mark.asyncio
async def test_apply_only_once(session: AsyncSession) -> None:
    await service.apply(
        session,
        ton_nano_swapped=to_nano(1),
        usdt_units_received=1_000_000,
        swap_message_hash=None,
    )

    with pytest.raises(FragError, match="already migrated"):
        await service.apply(
            session,
            ton_nano_swapped=to_nano(1),
            usdt_units_received=1_000_000,
            swap_message_hash=None,
        )


@pytest.mark.asyncio
async def test_apply_rejects_empty_swap(session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        await service.apply(
            session, ton_nano_swapped=0, usdt_units_received=1, swap_message_hash=None
        )


@pytest.mark.asyncio
async def test_ensure_migrated_raises_before_migration(session: AsyncSession) -> None:
    with pytest.raises(BalancesNotMigrated):
        await service.ensure_migrated(session)
