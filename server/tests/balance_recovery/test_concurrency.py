import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.balance_recovery.bulk import confirm_distribution, plan_distribution
from src.balance_recovery.service import apply_recovery, restore_balance
from src.config import settings
from src.deposit.service import deposit
from src.deposit.tasks import deposit_convert_ton
from src.enums import Currency, TransactionReason
from src.exceptions import BadRequest
from src.kit.database.models import Model
from src.models import (
    BalanceRestoration,
    RestorationBatch,
    TonTransaction,
    Transaction,
    User,
)
from src.models.deposits import Deposit, DepositStatus, GramDepositAlert
from src.stonfi.settlement import Receipt
from src.telegram_log.gram_alerts import deliver_gram_alert
from src.transaction.models import FTMetadata
from src.transaction.service import transaction
from tests.fixtures.database import get_database_url
from tests.stonfi.test_swap import get_simulation


@pytest_asyncio.fixture
async def sessions(worker_id):
    # Independent connections need committed rows; keep them out of other tests.
    schema = "race_" + uuid4().hex
    engine = create_async_engine(
        get_database_url(worker_id),
        connect_args={"server_settings": {"search_path": schema}},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.run_sync(Model.metadata.create_all)
        yield sessions
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await engine.dispose()


@pytest.mark.asyncio
async def test_deposit_restoration_purchase_race(
    sessions, mocker, valid_tc_transaction
):
    mocker.patch.object(settings, "API_PRICE_MARKUP", 0.01)
    mocker.patch("src.deposit.service.enqueue_new_deposit_admin_log_task")
    mocker.patch("src.transaction.service.enqueue_task")
    async with sessions.begin() as session:
        user = User(id=100, first_name="Test", balance=Decimal(80))
        session.add(user)
        await session.flush()
        await apply_recovery(
            session,
            rate=Decimal("1.25"),
            verified={100: Decimal(80)},
            expected_owed=Decimal(100),
        )
        await restore_balance(
            session,
            user_id=100,
            amount=Decimal(10),
            restored_by="test",
            idempotency_key=uuid4(),
        )
        pending = await deposit.create(session, user, 3.75, Currency.usdt)
    start = asyncio.Barrier(4)
    key = uuid4()

    async def run(operation):
        async with sessions.begin() as session:
            account = await session.get(User, 100)
            assert account.balance == 10
            await start.wait()
            if operation == "credit":
                incoming = TonTransaction(
                    hash="ab" * 32,
                    from_address="source",
                    to_address=settings.TON_ADDRESS,
                    nano_amount=1,
                )
                session.add(incoming)
                await deposit.complete_usdt(session, incoming, pending.hash, 3750000)
            elif operation == "buy":
                meta = FTMetadata(
                    recipient="r", recipient_username="test", stars_amount=50
                )
                await transaction.send_from_tc(
                    session,
                    valid_tc_transaction,
                    account,
                    TransactionReason.stars,
                    meta,
                )
            else:
                await restore_balance(
                    session,
                    user_id=100,
                    amount=Decimal(2),
                    restored_by="test",
                    idempotency_key=key,
                )

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        for operation in ["credit", "buy", "restore", "replay"]:
            group.create_task(run(operation))
    async with sessions() as session:
        user = await session.get(User, 100)
        purchase = (await session.scalars(select(Transaction))).one()
        assert purchase.amount == 5.28
        assert purchase.commission_from_owed == Decimal("0.0528")
        assert user.balance == Decimal("15.75") - Decimal("5.28")
        assert user.owed_balance == Decimal(88) - purchase.commission_from_owed
        assert len((await session.scalars(select(BalanceRestoration))).all()) == 2


@pytest.mark.asyncio
async def test_two_workers_can_only_broadcast_and_credit_once(sessions, mocker):
    q = get_simulation(1)
    async with sessions.begin() as session:
        user = User(id=100, first_name="Test", balance=Decimal(0))
        session.add(user)
        await session.flush()
        await apply_recovery(
            session,
            rate=Decimal(1),
            verified={100: Decimal(0)},
            expected_owed=Decimal(0),
        )
        pending = Deposit(
            user=user,
            hash="ton",
            amount=1,
            currency=Currency.ton,
            status=DepositStatus.converting,
        )
        session.add(pending)
    mocker.patch("src.deposit.tasks.stonfi_client.simulate_ton_to_usdt", return_value=q)
    notify = mocker.patch("src.deposit.tasks.enqueue_task")
    claimed = asyncio.Barrier(2)
    settled = asyncio.Barrier(2)
    broadcast = []

    async def simulate_send(*args, on_signed, **kwargs):
        await claimed.wait()
        message = uuid4().hex
        await on_signed(message)
        broadcast.append(message)

    async def receipt(*args):
        await settled.wait()
        return Receipt("cd" * 32, 1240000)

    mocker.patch("src.deposit.tasks.send_wallet_message", side_effect=simulate_send)
    mocker.patch("src.deposit.tasks.get_swap_receipt", side_effect=receipt)

    async def run():
        async with sessions() as session:
            await deposit_convert_ton(pending.id, session, mocker.Mock(), mocker.Mock())

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(run())
        group.create_task(run())
    async with sessions() as session:
        result = await session.get(Deposit, pending.id)
        assert result.status == DepositStatus.completed
        assert broadcast == [result.swap_message_hash]
        assert result.user.balance == Decimal("1.184438")
        notify.assert_called_once_with(deliver_gram_alert, deposit_id=pending.id)

    # A scheduler retry can race the initial dispatch. Only one may send.
    started = asyncio.Event()
    finish = asyncio.Event()

    async def hold_send(**kwargs):
        started.set()
        await finish.wait()

    send = mocker.patch(
        "src.telegram_log.gram_alerts.admin_telegram_notification_sender.send",
        side_effect=hold_send,
    )
    async with asyncio.timeout(5), sessions() as first, sessions() as second:
        task = asyncio.create_task(deliver_gram_alert(pending.id, first))
        await started.wait()
        await deliver_gram_alert(pending.id, second)
        finish.set()
        await task
        assert await second.get(GramDepositAlert, pending.id) is None
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_key", [True, False])
async def test_simultaneous_bulk_confirmations(sessions, same_key):
    async with sessions.begin() as session:
        session.add_all(
            User(id=i, first_name="Test", balance=Decimal(i)) for i in [1, 2]
        )
        await session.flush()
        await apply_recovery(
            session,
            rate=Decimal(1),
            verified={1: Decimal(1), 2: Decimal(2)},
            expected_owed=Decimal(3),
        )
        plan = await plan_distribution(session, "budget", Decimal("1.5"))
    start = asyncio.Barrier(2)
    key = uuid4()

    async def confirm(batch_id):
        try:
            async with sessions.begin() as session:
                await start.wait()
                return (
                    await confirm_distribution(
                        session,
                        key=batch_id,
                        mode="budget",
                        requested=plan.total,
                        digest=plan.digest,
                        restored_by="test",
                    )
                ).id
        except BadRequest as exc:
            if exc.status_code != 409:
                raise
            return None

    async with asyncio.timeout(10):
        results = await asyncio.gather(
            confirm(key), confirm(key if same_key else uuid4())
        )
    if same_key:
        assert results == [key, key]
    else:
        assert results.count(None) == 1
    async with sessions() as session:
        assert (await session.scalars(select(RestorationBatch))).one().id in results
        assert len((await session.scalars(select(BalanceRestoration))).all()) == 2
        assert (
            await session.execute(
                select(User.balance, User.owed_balance).order_by(User.id)
            )
        ).all() == [(Decimal("0.5"), Decimal("0.5")), (1, 1)]
