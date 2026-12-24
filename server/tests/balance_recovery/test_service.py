from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from src.balance_migration.service import balance_migration
from src.balance_recovery.service import (
    apply_recovery,
    preview_recovery,
    restore_balance,
)
from src.config import settings
from src.deposit.service import deposit as deposits
from src.enums import Currency, TransactionReason
from src.exceptions import BadRequest, FragError, InsufficientFunds
from src.models import (
    BalanceMigration,
    BalanceRestoration,
    BalanceSnapshot,
    Deposit,
    Transaction,
    User,
)
from src.postgres import AsyncSession
from src.transaction.models import FTMetadata
from src.transaction.service import transaction as purchases
from tests.fixtures.random_objects import create_ton_transaction

pytestmark = pytest.mark.asyncio
RATE = Decimal("1.25")
ORIGINAL = {101: Decimal("2.000000001"), 102: Decimal(0), 103: Decimal("0.000000001")}
TOTAL = Decimal("2.500002")


async def seed(session: AsyncSession) -> None:
    session.add_all(
        User(id=uid, first_name="Alice", balance=ton) for uid, ton in ORIGINAL.items()
    )
    await session.flush()


async def cutover(session: AsyncSession):
    return await apply_recovery(
        session, rate=RATE, verified=ORIGINAL, expected_owed=TOTAL
    )


async def test_preview_then_cutover(session: AsyncSession) -> None:
    await seed(session)
    plan = await preview_recovery(session, RATE, ORIGINAL)
    assert (plan.users, plan.affected, plan.total_ton, plan.total_owed) == (
        3,
        2,
        Decimal("2.000000002"),
        TOTAL,
    )
    assert await session.scalar(select(BalanceMigration)) is None
    assert await session.scalar(select(BalanceSnapshot)) is None
    assert (
        dict((await session.execute(select(User.id, User.balance))).all()) == ORIGINAL
    )
    assert await cutover(session) == plan
    migration = await balance_migration.get(session)
    assert migration
    assert migration.recovery
    assert migration.rate == RATE
    assert migration.ton_nano_swapped == migration.usdt_units_received == 0
    assert migration.swap_message_hash is None
    assert await session.scalar(select(func.sum(User.balance))) == 0
    assert await session.scalar(select(func.sum(User.owed_balance))) == TOTAL
    snapshots = (await session.scalars(select(BalanceSnapshot))).all()
    assert {s.user_id: s.original_ton for s in snapshots} == ORIGINAL
    assert all(s.migration_id == migration.id for s in snapshots)
    assert {s.user_id: s.initial_owed for s in snapshots} == {
        101: Decimal("2.500001"),
        102: 0,
        103: Decimal("0.000001"),
    }
    new_user = User(id=104, first_name="New")
    session.add(new_user)
    await session.flush()
    assert new_user.balance == new_user.owed_balance == 0
    with pytest.raises(FragError, match="already migrated"):
        await cutover(session)
    with pytest.raises(FragError, match="already migrated"):
        await balance_migration.apply(session, 100, 100, None)


async def test_swap_prevents_recovery(session: AsyncSession) -> None:
    await seed(session)
    await balance_migration.apply(session, 10**9, 10**6, None)
    with pytest.raises(FragError, match="already migrated"):
        await cutover(session)
    assert await session.scalar(select(BalanceSnapshot)) is None


@pytest.mark.parametrize(
    "verified",
    [
        None,
        {},
        {101: ORIGINAL[101]},
        {**ORIGINAL, 104: Decimal(0)},
        {**ORIGINAL, 101: ORIGINAL[103], 103: ORIGINAL[101]},
    ],
)
async def test_verification_fails_closed(session, verified):
    await seed(session)
    with pytest.raises(BadRequest):
        await apply_recovery(session, rate=RATE, verified=verified, expected_owed=TOTAL)
    assert await session.scalar(select(BalanceMigration)) is None
    assert await session.scalar(select(func.sum(User.owed_balance))) == 0
    assert (
        dict((await session.execute(select(User.id, User.balance))).all()) == ORIGINAL
    )


async def test_wrong_total_or_changed_balance(session):
    await seed(session)
    with pytest.raises(BadRequest, match="confirmed preview"):
        await apply_recovery(
            session, rate=RATE, verified=ORIGINAL, expected_owed=TOTAL + 1
        )
    user = await session.get(User, 101)
    user.balance += 1
    await session.flush()
    with pytest.raises(BadRequest, match="mismatched"):
        await cutover(session)
    assert await session.scalar(select(BalanceMigration)) is None


@pytest.mark.parametrize(
    "value", ["NaN", "Infinity", "-1", "0", "0.00000000001", "1e30"]
)
async def test_invalid_rate(session, value):
    await seed(session)
    with pytest.raises(BadRequest):
        await preview_recovery(session, Decimal(value))


async def test_partial_full_and_replay(session, save_fixture, mocker):
    await seed(session)
    await cutover(session)
    user = await session.get(User, 101)
    # Deposits after the cutover go directly to spendable funds.
    deposit = await deposits.create(session, user, 3.75, Currency.usdt)
    mocker.patch("src.deposit.service.enqueue_new_deposit_admin_log_task")
    transaction = await create_ton_transaction(save_fixture)
    transaction.to_address = settings.TON_ADDRESS
    await deposits.complete_usdt(session, transaction, deposit.hash, 3_750_000)
    assert user.balance == Decimal("3.75")
    assert user.owed_balance == Decimal("2.500001")
    kwargs = {
        "user_id": 101,
        "amount": Decimal("0.000001"),
        "restored_by": "operator",
        "idempotency_key": uuid4(),
    }
    first = await restore_balance(session, **kwargs)
    assert await restore_balance(session, **kwargs) == first
    assert first.balance_before == Decimal("3.75")
    assert first.balance_after == user.balance == Decimal("3.750001")
    assert first.owed_before == Decimal("2.500001")
    assert first.owed_after == user.owed_balance == Decimal("2.50")
    with pytest.raises(BadRequest, match="reused"):
        await restore_balance(session, **{**kwargs, "amount": Decimal(1)})
    await restore_balance(
        session,
        user_id=101,
        amount=user.owed_balance,
        restored_by="operator",
        idempotency_key=uuid4(),
    )
    assert user.balance == Decimal("6.250001")
    assert user.owed_balance == 0
    assert await restore_balance(session, **kwargs) == first
    assert (
        await session.scalar(select(func.count()).select_from(BalanceRestoration)) == 2
    )
    assert await session.scalar(select(func.count()).select_from(Deposit)) == 1
    assert await session.scalar(select(Transaction)) is None


@pytest.mark.parametrize("value", ["0", "-1", "3", "NaN", "Infinity", "0.0000001"])
async def test_invalid_restoration(session, value):
    await seed(session)
    await cutover(session)
    with pytest.raises(BadRequest):
        await restore_balance(
            session,
            user_id=101,
            amount=Decimal(value),
            restored_by="operator",
            idempotency_key=uuid4(),
        )
    assert await session.scalar(select(BalanceRestoration)) is None
    assert await session.scalar(select(func.sum(User.owed_balance))) == TOTAL


async def test_rollback_restoration(session):
    await seed(session)
    await cutover(session)
    async with session.begin_nested() as savepoint:
        await restore_balance(
            session,
            user_id=101,
            amount=Decimal("1.2"),
            restored_by="operator",
            idempotency_key=uuid4(),
        )
        await savepoint.rollback()
    assert await session.scalar(select(BalanceRestoration)) is None
    assert await session.scalar(select(func.sum(User.owed_balance))) == TOTAL
    assert await session.scalar(select(func.sum(User.balance))) == 0


async def test_owed_cannot_fund_purchase(session, valid_tc_transaction):
    user = User(id=201, first_name="Alice", balance=Decimal(100))
    session.add(user)
    await session.flush()
    await apply_recovery(
        session, rate=RATE, verified={201: Decimal(100)}, expected_owed=Decimal(125)
    )
    await session.refresh(user)
    metadata = FTMetadata(recipient="r", recipient_username="buyer", stars_amount=50)
    results = await purchases.charge_bulk_from_tc(
        session, user, TransactionReason.stars, [(valid_tc_transaction, metadata)]
    )
    assert isinstance(results[0], InsufficientFunds)
    with pytest.raises(InsufficientFunds):
        async with session.begin_nested():
            await purchases.send_from_tc(
                session, valid_tc_transaction, user, TransactionReason.stars, metadata
            )
    await session.refresh(user)
    assert user.balance == 0
    assert user.owed_balance == 125
    assert await session.scalar(select(Transaction)) is None
