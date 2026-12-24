import random
from decimal import Decimal

import pytest
from pytest_mock import MockerFixture
from ton_core import Address, Cell, JettonTransferBody, TextCommentBody, to_amount

from src.balance_migration.service import BalancesNotMigrated
from src.config import settings
from src.deposit.repository import DepositRepository
from src.deposit.service import deposit as deposit_service
from src.deposit.tasks import deposit_convert_ton
from src.deposit.ton_payload import TonDepositPayload
from src.enums import Currency
from src.exceptions import BadRequest, FragError, ResourceNotFound
from src.kit.pagination import PaginationParams
from src.models import BalanceMigration, User
from src.models.deposits import Deposit, DepositStatus
from src.postgres import AsyncSession
from tests.deposit.conftest import create_deposit
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_ton_transaction, rstr

pytestmark = pytest.mark.usefixtures("balances_migrated")


@pytest.mark.asyncio
async def test_creates_right(session: AsyncSession, user: User) -> None:
    deposit = await deposit_service.create(
        session=session,
        user=user,
        amount=settings.MIN_TON_DEPOSIT_AMOUNT + random.randint(1, 10),
        currency=Currency.ton,
    )

    repository = DepositRepository.from_session(session)
    found_pay = await repository.get_by_id(id=deposit.id)

    assert found_pay is not None
    assert found_pay.user == user


@pytest.mark.asyncio
async def test_raises_if_less_than_min_dep_amount(
    session: AsyncSession, user: User
) -> None:
    with pytest.raises(BadRequest):
        await deposit_service.create(
            session=session,
            user=user,
            amount=settings.MIN_TON_DEPOSIT_AMOUNT - 0.05,
            currency=Currency.ton,
        )


@pytest.mark.asyncio
async def test_raises_not_found_if_not_found(
    save_fixture: SaveFixture, session: AsyncSession
) -> None:
    transaction = await create_ton_transaction(
        save_fixture, amount=0.1, message_hash=rstr("any")
    )

    with pytest.raises(ResourceNotFound):
        await deposit_service.complete_ton(
            session=session, transaction=transaction, ref_hash=rstr("some")
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.5, 2, 52.25, 102.2125, 999.9, 10000])
async def test_complete_ton_before_migration_credits_ton_and_cannot_call_twice(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    amount: float,
    mocker: MockerFixture,
    balances_migrated: BalanceMigration,
) -> None:
    # balances are still GRAM valued, this GRAM is swapped with the wallet later
    await session.delete(balances_migrated)
    await session.flush()

    assert user.balance == 0
    enqueue_new_deposit_admin_log_task_mock = mocker.patch(
        "src.deposit.service.enqueue_new_deposit_admin_log_task"
    )

    hash = rstr("somehash")
    deposit = await create_deposit(
        save_fixture=save_fixture, user=user, amount=amount, hash=hash
    )
    transaction = await create_ton_transaction(
        save_fixture, amount=amount, message_hash="xxx0xxx"
    )

    transaction.to_address = Address(settings.TON_ADDRESS).to_str(
        is_user_friendly=False
    )
    await deposit_service.complete_ton(
        session=session, transaction=transaction, ref_hash=hash
    )

    assert user.balance == Decimal(str(deposit.amount))
    assert user.balance == to_amount(transaction.nano_amount)
    assert deposit.status == DepositStatus.completed
    assert deposit.credited_amount is None  # credited in GRAM, not USDT
    enqueue_new_deposit_admin_log_task_mock.assert_called_once_with(deposit=deposit)

    # And
    deposit.status = DepositStatus.pending
    with pytest.raises(FragError, match="Deposit already has transaction"):
        await deposit_service.complete_ton(
            session=session, transaction=transaction, ref_hash=hash
        )


@pytest.mark.asyncio
async def test_complete_ton_enqueues_conversion(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    mocker: MockerFixture,
) -> None:
    enqueue_task_mock = mocker.patch("src.deposit.service.enqueue_task")
    admin_log_mock = mocker.patch(
        "src.deposit.service.enqueue_new_deposit_admin_log_task"
    )

    hash = rstr("somehash")
    deposit = await create_deposit(save_fixture, user=user, amount=2, hash=hash)
    transaction = await create_ton_transaction(
        save_fixture, amount=2, message_hash="xxx0xxx"
    )
    transaction.to_address = settings.TON_ADDRESS

    await deposit_service.complete_ton(
        session=session, transaction=transaction, ref_hash=hash
    )

    assert user.balance == 0  # credited by the conversion task
    assert deposit.status == DepositStatus.converting
    assert deposit.ton_transaction == transaction
    enqueue_task_mock.assert_called_once_with(
        deposit_convert_ton, deposit_id=deposit.id
    )
    admin_log_mock.assert_not_called()

    with pytest.raises(FragError, match="Status is wrong"):
        await deposit_service.complete_ton(
            session=session, transaction=transaction, ref_hash=hash
        )


@pytest.mark.asyncio
async def test_complete_usdt_credits_balance(
    save_fixture: SaveFixture,
    session: AsyncSession,
    user: User,
    mocker: MockerFixture,
) -> None:
    admin_log_mock = mocker.patch(
        "src.deposit.service.enqueue_new_deposit_admin_log_task"
    )

    hash = rstr("somehash")
    deposit = await create_deposit(
        save_fixture, user=user, amount=12.5, hash=hash, currency=Currency.usdt
    )
    transaction = await create_ton_transaction(
        save_fixture, amount=0.000000001, message_hash="xxx0xxx"
    )
    transaction.to_address = settings.TON_ADDRESS

    await deposit_service.complete_usdt(
        session=session, transaction=transaction, ref_hash=hash, usdt_units=12_500_000
    )

    assert user.balance == 12.5
    assert deposit.status == DepositStatus.completed
    assert deposit.credited_amount == 12.5
    admin_log_mock.assert_called_once_with(deposit=deposit)


@pytest.mark.asyncio
async def test_complete_usdt_rejects_another_wallet(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    deposit = await create_deposit(save_fixture, user, amount=1, currency=Currency.usdt)
    transaction = await create_ton_transaction(save_fixture)
    transaction.to_address = "0:" + "ab" * 32
    with pytest.raises(BadRequest, match="destination"):
        await deposit_service.complete_usdt(
            session=session,
            transaction=transaction,
            ref_hash=deposit.hash,
            usdt_units=1_000_000,
        )
    assert deposit.status == DepositStatus.pending
    assert user.balance == 0


@pytest.mark.asyncio
async def test_complete_usdt_raises_on_different_amount(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    hash = rstr("somehash")
    await create_deposit(
        save_fixture, user=user, amount=12.5, hash=hash, currency=Currency.usdt
    )
    transaction = await create_ton_transaction(save_fixture, message_hash="xxx0xxx")
    transaction.to_address = settings.TON_ADDRESS

    with pytest.raises(BadRequest):
        await deposit_service.complete_usdt(
            session=session,
            transaction=transaction,
            ref_hash=hash,
            usdt_units=12_499_999,
        )

    assert user.balance == 0


@pytest.mark.asyncio
async def test_complete_usdt_raises_for_ton_deposit(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    hash = rstr("somehash")
    await create_deposit(save_fixture, user=user, amount=12.5, hash=hash)
    transaction = await create_ton_transaction(save_fixture, message_hash="xxx0xxx")
    transaction.to_address = settings.TON_ADDRESS

    with pytest.raises(BadRequest):
        await deposit_service.complete_usdt(
            session=session,
            transaction=transaction,
            ref_hash=hash,
            usdt_units=12_500_000,
        )

    assert user.balance == 0


@pytest.mark.asyncio
async def test_create_refuses_before_migration(
    session: AsyncSession, user: User, balances_migrated: BalanceMigration
) -> None:
    await session.delete(balances_migrated)
    await session.flush()

    with pytest.raises(BalancesNotMigrated):
        await deposit_service.create(
            session=session, user=user, amount=10, currency=Currency.usdt
        )


@pytest.mark.asyncio
async def test_create_usdt_rounds_to_jetton_decimals_and_checks_min(
    session: AsyncSession, user: User
) -> None:
    deposit = await deposit_service.create(
        session=session, user=user, amount=1.23456789, currency=Currency.usdt
    )
    assert deposit.amount == 1.234567
    assert deposit.currency == Currency.usdt

    with pytest.raises(BadRequest):
        await deposit_service.create(
            session=session,
            user=user,
            amount=settings.MIN_USDT_DEPOSIT_AMOUNT - 0.01,
            currency=Currency.usdt,
        )


@pytest.mark.asyncio
async def test_create_usdt_gives_jetton_transfer_to_wallet_with_ref(
    session: AsyncSession, user: User, mocker: MockerFixture, save_fixture: SaveFixture
) -> None:
    ref_hash = "SomekingoF-Hashxx"
    deposit = await create_deposit(
        save_fixture, user=user, amount=6.25, hash=ref_hash, currency=Currency.usdt
    )
    mocker.patch.object(deposit_service, "create", return_value=deposit)

    message = await deposit_service.create_usdt(session=session, user=user, amount=6.25)

    assert message.amount == "6250000"
    assert message.destination == settings.TON_ADDRESS
    assert message.jetton_master_address == settings.USDT_MASTER_ADDRESS

    body = Cell.one_from_boc(message.payload).begin_parse()
    transfer = JettonTransferBody.deserialize(body)
    assert transfer.jetton_amount == 6_250_000
    assert transfer.destination == Address(settings.TON_ADDRESS)
    assert transfer.forward_amount > 0  # otherwise there is no notification
    assert transfer.forward_payload is not None
    comment = TextCommentBody.deserialize(transfer.forward_payload.begin_parse())
    assert TonDepositPayload.from_comment(comment.text).ref_hash == ref_hash


@pytest.mark.asyncio
async def test_raises_bad_different_amounts(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    assert user.balance == 0

    hash = rstr("somehash")
    await create_deposit(
        save_fixture=save_fixture,
        user=user,
        amount=settings.MIN_TON_DEPOSIT_AMOUNT + random.randint(1, 10),
        hash=hash,
    )
    transaction = await create_ton_transaction(
        save_fixture,
        amount=settings.MIN_TON_DEPOSIT_AMOUNT + random.randint(20, 99),
        message_hash="xxx0xxx",
    )

    transaction.to_address = settings.TON_ADDRESS
    with pytest.raises(BadRequest, match="amount"):
        await deposit_service.complete_ton(
            session=session, transaction=transaction, ref_hash=hash
        )

    assert user.balance == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("recipient", ["0:" + "ab" * 32, "invalid", ""])
async def test_cannot_credit_another_wallet(
    save_fixture: SaveFixture,
    session: AsyncSession,
    deposit: Deposit,
    mocker: MockerFixture,
    recipient: str,
) -> None:
    notify = mocker.patch("src.deposit.service.enqueue_new_deposit_admin_log_task")
    transaction = await create_ton_transaction(save_fixture, amount=deposit.amount)
    transaction.to_address = recipient

    with pytest.raises(BadRequest, match="destination"):
        await deposit_service.complete_ton(
            session=session, transaction=transaction, ref_hash=deposit.hash
        )

    assert deposit.user.balance == 0
    assert deposit.status == DepositStatus.pending
    assert deposit.ton_transaction is None
    notify.assert_not_called()


@pytest.mark.asyncio
async def test_create_ton_right_payload_and_address(
    session: AsyncSession, user: User, mocker: MockerFixture, save_fixture: SaveFixture
) -> None:
    ref_hash = "SomekingoF-Hashxx"
    deposit = await create_deposit(save_fixture, user=user, amount=6.251, hash=ref_hash)

    mocker.patch.object(deposit_service, "create", return_value=deposit)

    deposit_req_msg = await deposit_service.create_ton(
        session=session, user=user, amount=6.251
    )

    assert deposit_req_msg.payload == TonDepositPayload(ref_hash=ref_hash).get_base64()
    assert deposit_req_msg.address == settings.TON_ADDRESS


@pytest.mark.asyncio
async def test_create_ton_memo_right_memo_and_address(
    session: AsyncSession, user: User, mocker: MockerFixture, save_fixture: SaveFixture
) -> None:
    ref_hash = "Other Ref_hash"
    deposit = await create_deposit(save_fixture, user=user, amount=6.251, hash=ref_hash)

    mocker.patch.object(deposit_service, "create", return_value=deposit)

    deposit_memo_resp = await deposit_service.create_ton_memo(
        session=session, user=user, amount=6.251
    )

    assert deposit_memo_resp.memo == TonDepositPayload(ref_hash=ref_hash).get_memo()
    assert deposit_memo_resp.address == settings.TON_ADDRESS


@pytest.mark.asyncio
async def test_fetch_list_gets_only_completed_and_failed(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    await create_deposit(
        save_fixture, user=user, amount=random.randint(1, 100) / 10, completed=True
    )
    await create_deposit(
        save_fixture, user=user, amount=random.randint(1, 100) / 10, completed=True
    )
    await create_deposit(
        save_fixture, user=user, amount=random.randint(1, 100) / 10, completed=False
    )
    # I know it is shit.
    deposit = Deposit(
        user=user,
        amount=42.42,
        hash="randomHashDoesNotMatter",
        status=DepositStatus.failed,
    )
    await save_fixture(deposit)

    pagination = PaginationParams(page=1, limit=100)
    deposits, count = await deposit_service.fetch_list(
        session=session, user=user, pagination=pagination
    )

    assert len(deposits) == 3
    assert count == len(deposits)


@pytest.mark.asyncio
async def test_fetch_list_gets_transactions(
    save_fixture: SaveFixture, session: AsyncSession, user: User
) -> None:
    transaction = await create_ton_transaction(
        save_fixture, amount=2.5291, hash="Usual hashiie"
    )
    await create_deposit(
        save_fixture,
        user=user,
        amount=2.5291,
        completed=True,
        ton_transaction=transaction,
    )
    await create_deposit(save_fixture, user=user, amount=9.25, completed=False)

    pagination = PaginationParams(page=1, limit=100)
    deposits, _ = await deposit_service.fetch_list(
        session=session, user=user, pagination=pagination
    )

    assert deposits[0].ton_transaction is not None
    assert deposits[0].ton_transaction.hash == "Usual hashiie"
