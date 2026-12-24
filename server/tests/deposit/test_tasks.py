import math
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture
from ton_core import Address, to_nano

from src.deposit.tasks import deposit_convert_ton, deposit_set_failed_to_expired_ones
from src.enums import Currency
from src.kit.jetton import from_usdt_units
from src.kit.utils import utc_now
from src.models import Deposit
from src.models.deposits import DepositStatus
from src.models.users import User
from src.postgres import AsyncSession
from src.stonfi.settlement import Receipt
from tests.fixtures.database import SaveFixture
from tests.fixtures.worker import FakeWalletManager
from tests.stonfi.test_swap import get_simulation


@pytest.mark.asyncio
async def test_set_failed_to_old_pending_deposits(
    save_fixture: SaveFixture, session: AsyncSession, user: User, user_second: User
) -> None:
    now = utc_now()

    deposit_pending_new = Deposit(
        user=user,
        amount=1.25,
        hash="pendingNewDepHash",
        status=DepositStatus.pending,
        created_at=now,
    )
    deposit_pending_new_2 = Deposit(
        user=user_second,
        amount=3,
        hash="pendingNewOtherHash",
        status=DepositStatus.pending,
        created_at=now,
    )
    deposit_pending_old = Deposit(
        user=user,
        amount=51.25,
        hash="somePendingHash",
        status=DepositStatus.pending,
        created_at=now - timedelta(hours=1.1),
    )
    deposit_completed_old = Deposit(
        user=user,
        amount=510,
        hash="diffieHash",
        status=DepositStatus.completed,
        created_at=now - timedelta(hours=1.1),
    )
    await save_fixture(deposit_pending_new)
    await save_fixture(deposit_pending_new_2)
    await save_fixture(deposit_pending_old)
    await save_fixture(deposit_completed_old)

    await deposit_set_failed_to_expired_ones(session=session)

    assert deposit_pending_new.status == DepositStatus.pending
    assert deposit_pending_new_2.status == DepositStatus.pending
    assert deposit_pending_old.status == DepositStatus.failed
    assert deposit_completed_old.status == DepositStatus.completed


class ImmediateGate:
    async def assert_owned(self):
        pass

    async def reserve_seqno(self, seqno):
        pass

    async def release_seqno_if_owned(self, seqno):
        return True

    @asynccontextmanager
    async def attempt(self):
        yield


@pytest.fixture
def simulate_mock(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch(
        "src.deposit.tasks.stonfi_client.simulate_ton_to_usdt",
        new_callable=AsyncMock,
        return_value=get_simulation(1),
    )


@pytest.fixture(autouse=True)
def receipt_mock(mocker):
    return mocker.patch(
        "src.deposit.tasks.get_swap_receipt", return_value=Receipt("ab" * 32, 1_240_000)
    )


@pytest.fixture
def admin_log_mock(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("src.deposit.tasks.enqueue_new_deposit_admin_log_task")


async def convert(deposit: Deposit, session: AsyncSession, manager: FakeWalletManager):
    await deposit_convert_ton(
        deposit_id=deposit.id,
        session=session,
        wallet_manager=manager,
        send_gate=ImmediateGate(),
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("balances_migrated")
async def test_convert_ton_credits_received_usdt_and_swaps_once(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    simulate_mock: AsyncMock,
    admin_log_mock: MagicMock,
) -> None:
    deposit = Deposit(
        user=user,
        amount=1,
        hash="convertingHash",
        status=DepositStatus.converting,
    )
    await save_fixture(deposit)
    manager = FakeWalletManager()

    for _ in range(2):  # a redelivered job does nothing twice
        await convert(deposit, session, manager)

    # actual receipt minus 0.045 GRAM of gas at the same rate
    expected = from_usdt_units(1_240_000 - math.ceil(45_000_000 * 1234708 / 10**9))
    assert deposit.status == DepositStatus.completed
    assert deposit.credited_amount == expected
    assert user.balance == Decimal(str(expected))
    assert deposit.swap_message_hash == "fake-outgoing-hash"
    admin_log_mock.assert_called_once_with(deposit=deposit)

    manager.wallet.client.send_message.assert_awaited_once()
    builder = manager.wallet.build_external_message.call_args.args[0][0]
    assert builder.destination == Address(get_simulation(1).offer_jetton_wallet)
    assert builder.amount == to_nano(1) + 185_000_000


@pytest.mark.asyncio
@pytest.mark.usefixtures("balances_migrated")
async def test_convert_ton_unsigned_failure_retries_without_early_credit(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    simulate_mock: AsyncMock,
    admin_log_mock: MagicMock,
) -> None:
    deposit = Deposit(
        user=user, amount=1, hash="convertingHash", status=DepositStatus.converting
    )
    await save_fixture(deposit)
    manager = FakeWalletManager()
    manager.wallet.build_external_message.side_effect = ConnectionError("down")

    with pytest.raises(ConnectionError):
        await convert(deposit, session, manager)

    await session.refresh(deposit)
    assert deposit.status == DepositStatus.converting
    assert deposit.swap_message_hash is None
    assert user.balance == 0
    admin_log_mock.assert_not_called()

    manager.wallet.build_external_message.side_effect = None
    await convert(deposit, session, manager)

    assert user.balance > 0
    assert deposit.swap_message_hash == "fake-outgoing-hash"
    admin_log_mock.assert_called_once()


@pytest.mark.asyncio
async def test_convert_ignores_usdt_deposits(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    simulate_mock: AsyncMock,
) -> None:
    deposit = Deposit(
        user=user,
        currency=Currency.usdt,
        amount=1,
        hash="usdtHash",
        status=DepositStatus.converting,
    )
    await save_fixture(deposit)
    manager = FakeWalletManager()

    await convert(deposit, session, manager)

    assert user.balance == 0
    simulate_mock.assert_not_called()
    manager.wallet.client.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("balances_migrated")
@pytest.mark.parametrize("failure", ["broadcast", "pending", "short"])
async def test_signed_swap_never_resends_or_credits_unverified_funds(
    save_fixture, session, user, simulate_mock, admin_log_mock, receipt_mock, failure
):
    deposit = Deposit(
        user=user, amount=1, hash="signed", status=DepositStatus.converting
    )
    await save_fixture(deposit)
    manager = FakeWalletManager()
    if failure == "broadcast":
        manager.wallet.client.send_message.side_effect = TimeoutError()
    elif failure == "pending":
        receipt_mock.side_effect = RuntimeError("Not indexed")
    else:
        receipt_mock.return_value = Receipt("cd" * 32, 1234707)
    with pytest.raises(
        (TimeoutError, RuntimeError), match="^$|Not indexed|signed minimum"
    ):
        await convert(deposit, session, manager)
    await session.refresh(deposit)
    assert deposit.status == DepositStatus.converting
    assert deposit.swap_message_hash == "fake-outgoing-hash"
    assert deposit.credited_amount is None
    assert user.balance == 0
    admin_log_mock.assert_not_called()
    receipt_mock.side_effect = None
    receipt_mock.return_value = Receipt("ab" * 32, 1240000)
    await convert(deposit, session, manager)
    assert deposit.status == DepositStatus.completed
    assert user.balance == Decimal("1.184438")
    assert deposit.swap_receipt_hash == "ab" * 32
    assert deposit.swap_received_units == 1240000
    admin_log_mock.assert_called_once()
    simulate_mock.assert_awaited_once()
    manager.wallet.client.send_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("balances_migrated")
async def test_duplicate_worker_loses_claim_before_broadcast(
    save_fixture, session, user, simulate_mock, admin_log_mock, receipt_mock
):
    from sqlalchemy import update

    deposit = Deposit(user=user, amount=1, hash="race", status=DepositStatus.converting)
    await save_fixture(deposit)
    manager = FakeWalletManager()

    async def won_elsewhere(offer):
        quote = get_simulation(1)
        await session.execute(
            update(Deposit)
            .where(Deposit.id == deposit.id)
            .values(
                swap_message_hash="winner",
                swap_router=quote.router_address,
                swap_usdt_wallet=quote.ask_jetton_wallet,
                swap_min_units=1234708,
                swap_fee_units=55562,
            )
        )
        return quote

    simulate_mock.side_effect = won_elsewhere
    await convert(deposit, session, manager)
    assert deposit.swap_message_hash == "winner"
    assert receipt_mock.await_args.args[0] == "winner"
    manager.wallet.client.send_message.assert_not_awaited()
    admin_log_mock.assert_called_once()
