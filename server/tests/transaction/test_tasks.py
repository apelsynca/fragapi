import random
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from freezegun import freeze_time
from pytest_mock import MockerFixture
from ton_core import (
    Address,
    Cell,
    ExternalMessage,
    WalletV5Params,
    to_nano,
)
from tonutils.contracts import WalletV5R1

from src.enums import Currency, TransactionReason
from src.exceptions import BadRequest, FragRequestValidationError, ResourceNotFound
from src.fee import fee_calculator
from src.kit.ton_connect import TonConnectMessage, TonConnectTransaction
from src.kit.utils import utc_now
from src.models import Transaction, User
from src.models.deposits import Deposit, DepositStatus
from src.postgres import AsyncSession
from src.telegram_log.tasks import admin_telegram_notification_send
from src.transaction.tasks import (
    DAILY_LOG_TEXT,
    fragment_transaction_process,
    process_purchases,
    transactions_log_daily_stats,
)
from src.wallet.manager import WalletManager
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import (
    create_ton_transaction,
    create_transaction,
    get_tc_transaction,
    rstr,
)
from tests.fixtures.ton_connect import get_usdt_transfer_payload
from tests.fixtures.worker import FakeWalletManager


class ImmediateGate:
    async def assert_owned(self):
        pass

    async def reserve_seqno(self, seqno):
        pass

    @asynccontextmanager
    async def attempt(self):
        yield


@pytest.fixture(autouse=True)
def inject_send_gate(mocker: MockerFixture):
    # Direct task calls bypass Taskiq's dependency injection.
    original = fragment_transaction_process.original_func

    async def with_gate(*args, **kwargs):
        kwargs.setdefault("send_gate", ImmediateGate())
        return await original(*args, **kwargs)

    mocker.patch.object(fragment_transaction_process, "original_func", with_gate)


@pytest.fixture
def enqueue_task_mock(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("src.transaction.tasks.enqueue_task")


@pytest_asyncio.fixture
async def valid_transaction(
    save_fixture: SaveFixture, valid_tc_transaction_hash: str, user: User
) -> Transaction:
    transaction = await create_ton_transaction(
        save_fixture,
        message_hash=valid_tc_transaction_hash,
        amount=0.05,
    )
    return await create_transaction(
        save_fixture, user=user, ton_transaction=transaction
    )


@pytest.mark.asyncio
async def test_process_transaction_raises_if_not_found(
    valid_tc_transaction: TonConnectTransaction,
    session: AsyncSession,
    wallet_manager: WalletManager,
) -> None:
    with pytest.raises(ResourceNotFound):
        await fragment_transaction_process(
            transaction_id=uuid.uuid4(),
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=wallet_manager,
        )


@pytest.mark.asyncio
async def test_process_raises_if_transaction_msg_hash_differ_from_tc_transaction(
    save_fixture: SaveFixture,
    valid_tc_transaction: TonConnectTransaction,
    user: User,
    session: AsyncSession,
    wallet_manager: WalletManager,
) -> None:
    transaction = await create_ton_transaction(
        save_fixture, message_hash="completely-wrong-hash"
    )
    frag_trans = await create_transaction(
        save_fixture, user=user, ton_transaction=transaction
    )

    with pytest.raises(BadRequest):
        await fragment_transaction_process(
            transaction_id=frag_trans.id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=wallet_manager,
        )


@pytest.mark.asyncio
async def test_process_raises_if_tc_msg_len_diff(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
    wallet_manager: WalletManager,
) -> None:
    valid_tc_transaction.messages.append(
        TonConnectMessage(address="", amount=0, payload="")
    )

    with pytest.raises(FragRequestValidationError):
        await fragment_transaction_process(
            transaction_id=valid_transaction.id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=wallet_manager,
        )


@pytest.mark.asyncio
async def test_process_calls_transfer(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
) -> None:
    tc_msg = valid_tc_transaction.messages[0]
    assert tc_msg.payload is not None

    wallet_manager_mock = MagicMock(spec=WalletManager)
    wallet_mock = MagicMock(spec=WalletV5R1)
    wallet_mock.balance = to_nano(25.2)
    wallet_mock.seqno.return_value = 1

    external_message_mock = MagicMock()
    external_message_mock.normalized_hash = "anyhash"
    wallet_mock.build_external_message.return_value = external_message_mock
    wallet_mock.client = MagicMock()
    wallet_mock.client.send_message = mocker_send = AsyncMock()

    wallet_manager_mock.get_wallet_for_usdt_transfer.return_value = wallet_mock

    # When
    await fragment_transaction_process(
        transaction_id=valid_transaction.id,
        tc_transaction=valid_tc_transaction,
        session=session,
        wallet_manager=wallet_manager_mock,
    )

    # Then
    padded_payload = tc_msg.payload + "=" * (-len(tc_msg.payload) % 4)
    body = Cell.one_from_boc(padded_payload)

    wallet_mock.build_external_message.assert_awaited_once()
    builder = wallet_mock.build_external_message.call_args.args[0][0]
    assert builder.destination == Address(tc_msg.address)
    assert builder.amount == tc_msg.amount
    assert builder.body == body
    assert wallet_mock.build_external_message.call_args.kwargs[
        "params"
    ] == WalletV5Params(
        valid_until=int(valid_tc_transaction.valid_until.timestamp()) + 10, seqno=1
    )
    mocker_send.assert_awaited_once_with(external_message_mock.as_hex)


@pytest.mark.asyncio
async def test_process_calls_validate_transaction(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    mocker: MockerFixture,
    session: AsyncSession,
) -> None:
    wallet_manager = FakeWalletManager()
    mock = mocker.patch(
        "src.transaction.tasks.validate_tc_transaction",
        side_effect=FragRequestValidationError([]),
    )

    with pytest.raises(FragRequestValidationError):
        await fragment_transaction_process(
            transaction_id=valid_transaction.id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=wallet_manager,
        )

    mock.assert_called_once_with(tc_transaction=valid_tc_transaction)
    wallet_manager.wallet.transfer.assert_not_called()


@pytest.mark.asyncio
async def test_process_sets_hash(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
) -> None:
    wallet_manager = FakeWalletManager()

    assert valid_transaction.ton_transaction.hash is None

    wallet_mock = MagicMock()
    wallet_mock.normalized_hash = "MyHash-ThatIt_Sh0uldSet"
    wallet_manager.wallet.build_external_message.return_value = wallet_mock

    await fragment_transaction_process(
        transaction_id=valid_transaction.id,
        tc_transaction=valid_tc_transaction,
        session=session,
        wallet_manager=wallet_manager,
    )

    assert valid_transaction.ton_transaction.hash == "MyHash-ThatIt_Sh0uldSet"


@pytest.mark.asyncio
async def test_completed_job_is_not_broadcast_twice(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
) -> None:
    manager = FakeWalletManager()
    for _ in range(2):
        await fragment_transaction_process(
            transaction_id=valid_transaction.id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=manager,
        )
    manager.wallet.client.send_message.assert_awaited_once()
    assert valid_transaction.outgoing_message_hash == "fake-outgoing-hash"


@pytest.mark.asyncio
async def test_timeout_persists_identifier_and_does_not_rebroadcast(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
) -> None:
    manager = FakeWalletManager()
    manager.wallet.client.send_message.side_effect = TimeoutError("response lost")
    transaction_id = valid_transaction.id
    with pytest.raises(TimeoutError, match="response lost"):
        await fragment_transaction_process(
            transaction_id=transaction_id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=manager,
        )
    await session.refresh(valid_transaction)
    assert valid_transaction.outgoing_message_hash == "fake-outgoing-hash"
    await fragment_transaction_process(
        transaction_id=valid_transaction.id,
        tc_transaction=valid_tc_transaction,
        session=session,
        wallet_manager=manager,
    )
    manager.wallet.client.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_queued_job_is_not_sent(
    valid_tc_transaction: TonConnectTransaction,
    valid_transaction: Transaction,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
) -> None:
    valid_tc_transaction.valid_until = utc_now() - timedelta(seconds=30)
    manager = FakeWalletManager()
    await fragment_transaction_process(
        transaction_id=valid_transaction.id,
        tc_transaction=valid_tc_transaction,
        session=session,
        wallet_manager=manager,
    )
    manager.wallet.client.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_open_database_transaction_while_waiting_or_broadcasting(
    valid_tc_transaction, valid_transaction, session, enqueue_task_mock
):
    class CheckingGate(ImmediateGate):
        @asynccontextmanager
        async def attempt(self):
            assert not session.in_transaction()
            yield

    manager = FakeWalletManager()

    async def broadcast(message):
        assert not session.in_transaction()

    manager.wallet.client.send_message.side_effect = broadcast
    await fragment_transaction_process(
        transaction_id=valid_transaction.id,
        tc_transaction=valid_tc_transaction,
        session=session,
        wallet_manager=manager,
        send_gate=CheckingGate(),
    )


@pytest.mark.asyncio
async def test_pre_broadcast_failure_propagates_and_rolls_back(
    valid_tc_transaction, valid_transaction, session, enqueue_task_mock
):
    manager = FakeWalletManager()
    manager.wallet.build_external_message.side_effect = ConnectionError("provider down")
    with pytest.raises(ConnectionError, match="provider down"):
        await fragment_transaction_process(
            transaction_id=valid_transaction.id,
            tc_transaction=valid_tc_transaction,
            session=session,
            wallet_manager=manager,
        )
    assert not session.in_transaction()
    manager.wallet.client.send_message.assert_not_awaited()
    assert fragment_transaction_process.labels["retry_on_error"] is True


async def create_user(save_fixture: SaveFixture, *, balance: float = 0) -> User:
    user = User(first_name=rstr("Mock"), username=rstr("test_"), balance=balance)
    await save_fixture(user)
    return user


# only for dep test
async def create_deposit(
    save_fixture: SaveFixture,
    user: User,
    amount: float,
    created_at: datetime,
    *,
    completed: bool = True,
    currency: Currency = Currency.usdt,
    credited_amount: float | None = None,
) -> Deposit:
    deposit = Deposit(
        user=user,
        currency=currency,
        amount=amount,
        credited_amount=(credited_amount or amount) if completed else None,
        hash=rstr("mock_hash"),
        ton_transaction=None,
        status=DepositStatus.completed if completed else DepositStatus.pending,
        created_at=created_at,
    )
    await save_fixture(deposit)
    return deposit


async def create_transaction_with_ton_transaction(
    save_fixture: SaveFixture,
    user: User,
    *,
    amount: float | None = None,
    created_at: datetime | None = None,
) -> Transaction:
    # message_hash valid?
    transaction = await create_ton_transaction(save_fixture, amount=amount)

    frag_t = Transaction(
        user=user,
        recipient=rstr("recipient"),
        recipient_username=rstr("username"),
        amount=amount if amount is not None else random.randint(1, 250) / 100,
        ton_transaction=transaction,
        reason=TransactionReason.stars,
        created_at=utc_now() if created_at is None else created_at,
    )
    await save_fixture(frag_t)

    return frag_t


@freeze_time("2026-02-06")
@pytest.mark.asyncio
async def test_log_daily_stats_right_text(
    save_fixture: SaveFixture,
    enqueue_task_mock: MagicMock,
    user: User,
    user_second: User,
    session: AsyncSession,
) -> None:
    yesterday_dt = utc_now() - timedelta(days=1)

    await create_transaction_with_ton_transaction(save_fixture, user, amount=5.25)
    await create_transaction_with_ton_transaction(
        save_fixture, user, amount=2.50, created_at=yesterday_dt
    )
    await create_transaction_with_ton_transaction(
        save_fixture,
        user_second,
        amount=5.25,
        created_at=yesterday_dt + timedelta(minutes=52),
    )
    await create_transaction_with_ton_transaction(
        save_fixture,
        user_second,
        amount=3.25,
        created_at=yesterday_dt - timedelta(days=1),
    )

    await transactions_log_daily_stats(session)

    enqueue_task_mock.assert_called_once_with(
        admin_telegram_notification_send,
        text=DAILY_LOG_TEXT.format(
            date=yesterday_dt.date().strftime("%m-%d"),
            total_balance=0,
            volume=7.75,
            raw_commission_amount=fee_calculator.approx_before_fees(7.75),
            transactions_count=2,
            transactions_unique_users=2,
            new_users_count=0,
            deposits_count=0,
            deposits_amount=0,
            ton_deposits_amount=0,
            deposit_requests_count=0,
            users_total_count=2,
        )
        + "\n\n<b>Top clients by volume</b>\n"
        + f"1. {user_second.html_telegram_link} — <b>5.25 USDT</b>\n"
        + f"2. {user.html_telegram_link} — <b>2.50 USDT</b>",
        with_notification=False,
    )


@freeze_time("2026-12-12")
@pytest.mark.asyncio
async def test_log_empty_text(
    enqueue_task_mock: MagicMock, session: AsyncSession
) -> None:
    yesterday_dt = utc_now() - timedelta(days=1)

    await transactions_log_daily_stats(session)

    enqueue_task_mock.assert_called_once_with(
        admin_telegram_notification_send,
        text=DAILY_LOG_TEXT.format(
            date=yesterday_dt.date().strftime("%m-%d"),
            total_balance=0,
            volume=0,
            raw_commission_amount=0,
            transactions_count=0,
            transactions_unique_users=0,
            new_users_count=0,
            deposits_count=0,
            deposits_amount=0,
            ton_deposits_amount=0,
            deposit_requests_count=0,
            users_total_count=0,
        ),
        with_notification=False,
    )


@pytest.mark.asyncio
async def test_log_right_unique_users_and_total_balance(
    save_fixture: SaveFixture, enqueue_task_mock: MagicMock, session: AsyncSession
) -> None:
    yesterday_dt = utc_now() - timedelta(days=1)

    users = [
        await create_user(save_fixture, balance=3),
        await create_user(save_fixture, balance=1.07),
        await create_user(save_fixture, balance=1.05),
        await create_user(save_fixture),
    ]

    for user in users:
        await create_transaction_with_ton_transaction(
            save_fixture, user, amount=5, created_at=yesterday_dt
        )
        await create_transaction_with_ton_transaction(
            save_fixture, user, amount=3, created_at=yesterday_dt
        )

    await transactions_log_daily_stats(session)

    users_count = len(users)
    enqueue_task_mock.assert_called_once_with(
        admin_telegram_notification_send,
        text=DAILY_LOG_TEXT.format(
            date=yesterday_dt.date().strftime("%m-%d"),
            total_balance=5.12,
            volume=8 * users_count,
            raw_commission_amount=fee_calculator.approx_before_fees(8 * users_count),
            transactions_count=users_count * 2,
            transactions_unique_users=users_count,
            new_users_count=0,
            deposits_count=0,
            deposits_amount=0,
            ton_deposits_amount=0,
            deposit_requests_count=0,
            users_total_count=users_count,
        )
        + "\n\n<b>Top clients by volume</b>\n"
        + "\n".join(
            f"{rank}. {client.html_telegram_link} — <b>8.00 USDT</b>"
            for rank, client in enumerate(sorted(users, key=lambda u: u.id)[:3], 1)
        ),
        with_notification=False,
    )


@pytest.mark.asyncio
async def test_log_right_new_users(
    save_fixture: SaveFixture, enqueue_task_mock: MagicMock, session: AsyncSession
) -> None:
    yesterday_dt = utc_now() - timedelta(days=1)

    for _ in range(3):  # create unique users
        user = User(
            first_name=rstr("Mock"), username=rstr("test_"), created_at=yesterday_dt
        )
        await save_fixture(user)

    await transactions_log_daily_stats(session)

    enqueue_task_mock.assert_called_once_with(
        admin_telegram_notification_send,
        text=DAILY_LOG_TEXT.format(
            date=yesterday_dt.date().strftime("%m-%d"),
            total_balance=0,
            volume=0,
            raw_commission_amount=0,
            transactions_count=0,
            transactions_unique_users=0,
            new_users_count=3,
            deposits_count=0,
            deposits_amount=0,
            ton_deposits_amount=0,
            deposit_requests_count=0,
            users_total_count=3,
        ),
        with_notification=False,
    )


@pytest.mark.asyncio
async def test_log_right_new_deposits(
    save_fixture: SaveFixture,
    enqueue_task_mock: MagicMock,
    session: AsyncSession,
) -> None:
    yesterday_dt = utc_now() - timedelta(days=1)

    users = [
        User(first_name=rstr("mockName"), username="gennie", created_at=yesterday_dt),
        User(first_name=rstr("mockName"), username="bynnie", created_at=yesterday_dt),
        User(first_name=rstr("mockName"), username="vinnie", created_at=yesterday_dt),
    ]

    await create_deposit(
        save_fixture, user=users[0], amount=5.25, created_at=yesterday_dt
    )
    await create_deposit(save_fixture, user=users[0], amount=1.85, created_at=utc_now())
    await create_deposit(save_fixture, user=users[2], amount=3, created_at=yesterday_dt)
    await create_deposit(save_fixture, user=users[1], amount=1.11, created_at=utc_now())
    await create_deposit(
        save_fixture,
        user=users[1],
        amount=3.22,
        created_at=yesterday_dt,
        completed=False,
    )
    await create_deposit(
        save_fixture,
        user=users[2],
        amount=2,
        created_at=yesterday_dt,
        currency=Currency.ton,
        credited_amount=2.5,
    )

    for user in users:
        await save_fixture(user)

    await transactions_log_daily_stats(session)

    enqueue_task_mock.assert_called_once_with(
        admin_telegram_notification_send,
        text=DAILY_LOG_TEXT.format(
            date=yesterday_dt.date().strftime("%m-%d"),
            total_balance=0,
            volume=0,
            raw_commission_amount=0,
            transactions_count=0,
            transactions_unique_users=0,
            new_users_count=3,
            deposits_count=3,
            deposits_amount=10.75,
            ton_deposits_amount=2,
            deposit_requests_count=4,
            users_total_count=3,
        ),
        with_notification=False,
    )


def _bulk_purchase_tc(ref: str, valid_for: timedelta) -> TonConnectTransaction:
    tc_transaction = get_tc_transaction(
        messages=[
            TonConnectMessage(
                address="UQANtyTiJuWgo5cTdrVlzpTzhYD3Heg3ssPoeAW2dM2v6nR1",
                amount=to_nano("0.05"),
                payload=get_usdt_transfer_payload(1, ref),
            )
        ]
    )
    tc_transaction.valid_until = utc_now() + valid_for
    return tc_transaction


async def _bulk_purchases(
    save_fixture: SaveFixture, user: User
) -> tuple[list[Transaction], list[TonConnectTransaction]]:
    tc_transactions = [
        _bulk_purchase_tc(rstr("Ref#"), timedelta(seconds=60)),
        _bulk_purchase_tc(rstr("Ref#"), timedelta(seconds=20)),
    ]
    transactions = []
    for tc_transaction in tc_transactions:
        tc_msg = tc_transaction.messages[0]
        message_hash = ExternalMessage(
            dest=Address(tc_msg.address), body=tc_msg.get_payload_cell()
        ).normalized_hash
        ton_transaction = await create_ton_transaction(
            save_fixture, message_hash=message_hash, amount=0.05
        )
        transactions.append(
            await create_transaction(
                save_fixture, user=user, ton_transaction=ton_transaction
            )
        )
    return transactions, tc_transactions


@pytest.mark.asyncio
async def test_bulk_sends_all_purchases_in_one_message_once(
    save_fixture: SaveFixture,
    user: User,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
) -> None:
    transactions, tc_transactions = await _bulk_purchases(save_fixture, user)
    manager = FakeWalletManager()
    check_wallet = AsyncMock(return_value=manager.wallet)
    manager.get_wallet_for_usdt_transfer = check_wallet

    for _ in range(2):
        await process_purchases(
            session,
            [t.id for t in transactions],
            tc_transactions,
            manager,
            ImmediateGate(),
        )

    manager.wallet.client.send_message.assert_awaited_once()
    check_wallet.assert_awaited_once_with(
        jetton_wallet_address=Address(tc_transactions[0].messages[0].address),
        ton_amount=to_nano("0.10"),
        usdt_units=2_000_000,
    )
    build = manager.wallet.build_external_message
    build.assert_awaited_once()
    builders = build.call_args.args[0]
    assert [b.body for b in builders] == [
        tc.messages[0].get_payload_cell() for tc in tc_transactions
    ]
    # Shortest validity of the batch wins.
    assert build.call_args.kwargs["params"].valid_until == (
        int(tc_transactions[1].valid_until.timestamp()) + 10
    )
    for transaction in transactions:
        assert transaction.outgoing_message_hash == "fake-outgoing-hash"
        assert transaction.sent_at is not None
        # One wallet message, so every purchase carries the same hash.
        assert transaction.ton_transaction.hash == "fake-outgoing-hash"


@pytest.mark.asyncio
async def test_bulk_expired_batch_is_not_sent(
    save_fixture: SaveFixture,
    user: User,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
) -> None:
    transactions, tc_transactions = await _bulk_purchases(save_fixture, user)
    tc_transactions[1].valid_until = utc_now() - timedelta(seconds=30)
    manager = FakeWalletManager()

    await process_purchases(
        session,
        [t.id for t in transactions],
        tc_transactions,
        manager,
        ImmediateGate(),
    )

    manager.wallet.client.send_message.assert_not_awaited()
    assert all(t.outgoing_message_hash is None for t in transactions)


@pytest.mark.asyncio
async def test_bulk_enqueues_one_digest_instead_of_a_log_per_purchase(
    save_fixture: SaveFixture,
    user: User,
    session: AsyncSession,
    enqueue_task_mock: MagicMock,
    mocker: MockerFixture,
) -> None:
    single_mock = mocker.patch(
        "src.transaction.tasks.enqueue_transaction_admin_log_task"
    )
    digest_mock = mocker.patch(
        "src.transaction.tasks.enqueue_bulk_transaction_admin_log_tasks"
    )
    transactions, tc_transactions = await _bulk_purchases(save_fixture, user)

    await process_purchases(
        session,
        [t.id for t in transactions],
        tc_transactions,
        FakeWalletManager(),
        ImmediateGate(),
    )

    single_mock.assert_not_called()
    digest_mock.assert_called_once()
    assert [t.id for t in digest_mock.call_args.kwargs["transactions"]] == [
        t.id for t in transactions
    ]


@pytest.mark.asyncio
async def test_worker_rejects_changed_gas_and_duplicate_purchase(
    session, valid_transaction, valid_tc_transaction
):
    manager = FakeWalletManager()
    valid_tc_transaction.messages[0].amount += 1
    with pytest.raises(BadRequest, match="gas"):
        await process_purchases(
            session,
            [valid_transaction.id],
            [valid_tc_transaction],
            manager,
            ImmediateGate(),
        )
    valid_tc_transaction.messages[0].amount -= 1
    with pytest.raises(BadRequest, match="distinct"):
        await process_purchases(
            session,
            [valid_transaction.id] * 2,
            [valid_tc_transaction] * 2,
            manager,
            ImmediateGate(),
        )
    manager.wallet.build_external_message.assert_not_called()
