from secrets import token_urlsafe
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture
from pytonapi.exceptions import TONAPIBadRequestError, TONAPINotFoundError
from ton_core import Address, TextCommentBody, begin_cell

from src.config import settings
from src.deposit.service import DepositService
from src.deposit.ton_payload import TonDepositPayload
from src.exceptions import BadRequest, FragError, ResourceNotFound
from src.kit.jetton import JETTON_TRANSFER_NOTIFICATION_OP
from src.logging import Logger
from src.models import TonTransaction
from src.postgres import AsyncSession
from src.ton_transaction.service import TonTransactionService
from src.tonapi.schemas import TonAPIWebhookMessage
from src.tonapi.service import tonapi as tonapi_service
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import (
    create_ton_transaction,
    create_tonapi_transaction_mock,
    rstr,
)

WALLET_RAW = Address(settings.TON_ADDRESS).to_str(is_user_friendly=False)


@pytest.fixture
def transaction_service_mock(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "src.tonapi.service.ton_transaction_service", spec=TonTransactionService
    )


@pytest.fixture
def deposit_service(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("src.tonapi.service.deposit_service", spec=DepositService)


@pytest.fixture(autouse=True)
def sleep_mock(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("src.tonapi.service.asyncio.sleep", new_callable=AsyncMock)


@pytest.fixture(autouse=True)
def tonapi_rest_client_mock(mocker: MockerFixture) -> MagicMock:
    mock_client = AsyncMock()
    mock_rest = mocker.patch("src.tonapi.service.TonapiRestClient").return_value

    mock_rest.__aenter__.return_value = mock_client
    mock_rest.__aexit__.return_value = None

    return mock_client  # important


@pytest.fixture
def valid_webhook_message() -> TonAPIWebhookMessage:
    return get_webhook_message(
        event_type="account_tx",
        account_id=WALLET_RAW,
        tx_hash="97264395BD65A255A429B11326C84128B7D70FFED7949ABAE3036D506BA38621",
    )


def get_webhook_message(
    *,
    event_type: str | None = "account_tx",
    account_id: str | None = None,
    tx_hash: str | None = None,
    lt: int | None = None,
) -> TonAPIWebhookMessage:
    return TonAPIWebhookMessage(
        event_type=rstr("wrong_event") if event_type is None else event_type,
        account_id=rstr("canbeany") if account_id is None else account_id,
        lt=1000 if lt is None else lt,
        tx_hash="ab" * 32 if tx_hash is None else tx_hash,
    )


@pytest.mark.asyncio
async def test_raises_wrong_event_type(session: AsyncSession) -> None:
    webhook_message = get_webhook_message(event_type="wrong_event")

    with pytest.raises(FragError, match="event type"):
        await tonapi_service.process_webhook_acc_tx(
            session=session, webhook_message=webhook_message
        )


@pytest.mark.asyncio
async def test_raises_wrong_account_id(session: AsyncSession) -> None:
    wrong_account_id = Address(
        "UQBKDU9Ws58AyUg32EFMliW2eTNloL6wKXcWnZu-hZMiN-Do"
    ).to_str(is_user_friendly=False)
    assert wrong_account_id != WALLET_RAW

    webhook_message = get_webhook_message(
        event_type="account_tx", account_id=wrong_account_id
    )

    with pytest.raises(FragError, match="account id"):
        await tonapi_service.process_webhook_acc_tx(
            session=session, webhook_message=webhook_message
        )


@pytest.mark.asyncio
async def test_get_bc_trans_raises_not_found_on_tonapi_not_found(
    tonapi_rest_client_mock: MagicMock,
) -> None:
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = (
        TONAPINotFoundError(status=404, message="My message")
    )

    with pytest.raises(ResourceNotFound):
        await tonapi_service.get_blockchain_transaction(
            tx_hash="0e7cc4e87ad9be07b952be5c11b23c47ba6df0009773b0898a0eb5a58bffb87c"
        )


@pytest.mark.asyncio
async def test_get_bc_trans_raises_bad_request_on_tonapi_bad_request(
    tonapi_rest_client_mock: MagicMock, mocker: MockerFixture
) -> None:
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = (
        TONAPIBadRequestError(status=400, message="Bad request")
    )

    get_blockchain_transaction_spy = mocker.spy(
        tonapi_service, "get_blockchain_transaction"
    )

    with pytest.raises(BadRequest):
        await tonapi_service.get_blockchain_transaction(tx_hash=rstr("invalid-hash"))

    get_blockchain_transaction_spy.assert_called_once()


@pytest.mark.asyncio
async def test_get_bc_trans_retries(
    tonapi_rest_client_mock: MagicMock, mocker: MockerFixture
) -> None:
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = (
        TONAPINotFoundError(status=404, message="Not found")
    )
    procc_bc_trans_with_retry_spy = mocker.spy(
        tonapi_service, "_search_bc_trans_with_retry"
    )

    with pytest.raises(ResourceNotFound):
        await tonapi_service.get_blockchain_transaction(
            tx_hash=rstr("good hash need here")
        )

    assert procc_bc_trans_with_retry_spy.call_count == tonapi_service.RETRY_LIMIT


@pytest.mark.asyncio
async def test_logs_on_get_tx_not_found_and_does_not_call(
    deposit_service: MagicMock,
    session: AsyncSession,
    mocker: MockerFixture,
    tonapi_rest_client_mock: MagicMock,
    valid_webhook_message: TonAPIWebhookMessage,
) -> None:
    log_mock = mocker.patch("src.tonapi.service.log")
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = (
        TONAPINotFoundError(status=404, message="Not found or smth")
    )

    # When
    with pytest.raises(FragError) as error:
        await tonapi_service.process_webhook_acc_tx(
            session=session, webhook_message=valid_webhook_message
        )
    assert error.value.status_code == 503
    deposit_service.complete_ton.assert_not_called()
    log_mock.warning.assert_called_once_with(
        "tonapi.process_webhook_acc_tx transaction is not found",
        tx_hash="97264395BD65A255A429B11326C84128B7D70FFED7949ABAE3036D506BA38621",
    )


@pytest.mark.asyncio
async def test_logs_on_get_tx_bad_request_and_does_not_call(
    deposit_service: MagicMock,
    session: AsyncSession,
    mocker: MockerFixture,
    tonapi_rest_client_mock: MagicMock,
) -> None:
    webhook_message = get_webhook_message(
        tx_hash="bad_tx_hash",
        account_id=WALLET_RAW,
    )

    log_mock = mocker.patch("src.tonapi.service.log")
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = (
        TONAPIBadRequestError(status=400, message="Bad request")
    )

    # When
    await tonapi_service.process_webhook_acc_tx(
        session=session, webhook_message=webhook_message
    )

    deposit_service.complete_ton.assert_not_called()
    log_mock.warning.assert_called_once_with(
        "tonapi.process_webhook_acc_tx transaction bad request",
        tx_hash="bad_tx_hash",
    )


@pytest.mark.asyncio
async def test_logs_on_get_tx_any_error_and_does_not_call(
    deposit_service: MagicMock,
    session: AsyncSession,
    mocker: MockerFixture,
    tonapi_rest_client_mock: MagicMock,
    valid_webhook_message: TonAPIWebhookMessage,
) -> None:
    log_mock = mocker.patch("src.tonapi.service.log")
    exc = Exception("Random exception")
    tonapi_rest_client_mock.blockchain.get_transaction.side_effect = exc

    # When
    with pytest.raises(FragError) as error:
        await tonapi_service.process_webhook_acc_tx(
            session=session, webhook_message=valid_webhook_message
        )
    assert error.value.status_code == 503
    deposit_service.complete_ton.assert_not_called()
    log_mock.exception.assert_called_once_with(
        "tonapi.process_webhook_acc_tx unknown exception"
    )


@pytest.mark.asyncio
async def test_old_delivery_is_still_processed(
    save_fixture: SaveFixture,
    deposit_service: MagicMock,
    session: AsyncSession,
    mocker: MockerFixture,
    tonapi_rest_client_mock: MagicMock,
    transaction_service_mock: MagicMock,
) -> None:
    ref_hash = token_urlsafe(12)  # Random hashik

    webhook_message = get_webhook_message(
        event_type="account_tx",
        account_id=WALLET_RAW,
        lt=1,
        tx_hash="ab" * 32,
    )

    usual_transaction = await create_ton_transaction(
        save_fixture, amount=0, message_hash=""
    )
    transaction_service_mock.create_as_tonapi_internal.return_value = usual_transaction

    tonapi_tx_mock = create_tonapi_transaction_mock(
        hash=webhook_message.tx_hash,
        source_address_raw="0:" + "42" * 32,
        destination_address_raw=WALLET_RAW,
    )
    tonapi_rest_client_mock.blockchain.get_transaction.return_value = tonapi_tx_mock

    mocker.patch.object(
        TonDepositPayload,
        "from_tonapi_transaction",
        return_value=TonDepositPayload(ref_hash),
    )

    # Doing shi
    await tonapi_service.process_webhook_acc_tx(
        session=session, webhook_message=webhook_message
    )

    tonapi_rest_client_mock.blockchain.get_transaction.assert_called_once_with(
        transaction_id="ab" * 32
    )
    transaction_service_mock.create_as_tonapi_internal.assert_called_once_with(
        session=session, tonapi_transaction=tonapi_tx_mock
    )
    deposit_service.complete_ton.assert_called_once_with(
        session=session, transaction=usual_transaction, ref_hash=ref_hash
    )


@pytest.mark.asyncio
async def test_if_wrong_comment_hash_resolve_logs_and_returns(
    ton_transaction: TonTransaction,
    transaction_service_mock: MagicMock,
    session: AsyncSession,
    valid_webhook_message: TonAPIWebhookMessage,
    mocker: MockerFixture,
    tonapi_rest_client_mock: MagicMock,
) -> None:
    log_mock = mocker.patch("src.tonapi.service.log", spec=Logger)

    tonapi_tx_mock = create_tonapi_transaction_mock(
        hash=valid_webhook_message.tx_hash,
        source_address_raw="0:" + "42" * 32,
        comment="Unrecognized memo",
        destination_address_raw=WALLET_RAW,
    )
    tonapi_rest_client_mock.blockchain.get_transaction.return_value = tonapi_tx_mock

    from_ta_t_mock = mocker.spy(TonDepositPayload, "from_tonapi_transaction")
    transaction_service_mock.create_as_tonapi_internal.return_value = ton_transaction

    await tonapi_service.process_webhook_acc_tx(
        session=session, webhook_message=valid_webhook_message
    )

    from_ta_t_mock.assert_called_once_with(tonapi_tx_mock)
    log_mock.warning.assert_called_once_with(
        "tonapi.process_webhook_acc_tx transaction with unresolved payload hash",
        account_id=valid_webhook_message.account_id,
    )


def get_jetton_notify_raw_body(amount: int, comment: str, *, in_ref: bool) -> str:
    comment_cell = TextCommentBody(comment).serialize()
    builder = (
        begin_cell()
        .store_uint(JETTON_TRANSFER_NOTIFICATION_OP, 32)
        .store_uint(0, 64)
        .store_coins(amount)
        .store_address(Address("UQDljKm7IVGJ8BhR50rnCEJ9nu7QPyJkX_MzF9u1PKSn2U9f"))
    )
    if in_ref:
        builder.store_bit(1).store_ref(comment_cell)
    else:
        builder.store_bit(0).store_slice(comment_cell.begin_parse())
    return builder.end_cell().to_boc().hex()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_ref", [True, False])
async def test_usdt_jetton_notify_completes_usdt_deposit(
    save_fixture: SaveFixture,
    deposit_service: MagicMock,
    session: AsyncSession,
    tonapi_rest_client_mock: MagicMock,
    transaction_service_mock: MagicMock,
    usdt_jetton_wallet_address: Address,
    in_ref: bool,
) -> None:
    ref_hash = token_urlsafe(12)
    usual_transaction = await create_ton_transaction(
        save_fixture, amount=0, message_hash=""
    )
    transaction_service_mock.create_as_tonapi_internal.return_value = usual_transaction

    tonapi_tx_mock = create_tonapi_transaction_mock(
        hash="ab" * 32,
        source_address_raw=usdt_jetton_wallet_address.to_str(is_user_friendly=False),
        destination_address_raw=WALLET_RAW,
        account_address_raw=WALLET_RAW,
        body_op_name="jetton_notify",
        raw_body=get_jetton_notify_raw_body(
            12_500_000, TonDepositPayload(ref_hash).get_memo(), in_ref=in_ref
        ),
    )
    tonapi_rest_client_mock.blockchain.get_transaction.return_value = tonapi_tx_mock

    await tonapi_service.process_webhook_acc_tx(
        session=session,
        webhook_message=get_webhook_message(account_id=WALLET_RAW),
    )

    deposit_service.complete_usdt.assert_called_once_with(
        session=session,
        transaction=usual_transaction,
        ref_hash=ref_hash,
        usdt_units=12_500_000,
    )
    deposit_service.complete_ton.assert_not_called()


@pytest.mark.asyncio
async def test_jetton_notify_from_other_jetton_wallet_is_ignored(
    save_fixture: SaveFixture,
    deposit_service: MagicMock,
    session: AsyncSession,
    tonapi_rest_client_mock: MagicMock,
    transaction_service_mock: MagicMock,
) -> None:
    transaction_service_mock.create_as_tonapi_internal.return_value = (
        await create_ton_transaction(save_fixture, amount=0, message_hash="")
    )
    # e.g. a fake jetton, or anyone just sending a notification-looking message
    tonapi_tx_mock = create_tonapi_transaction_mock(
        hash="ab" * 32,
        source_address_raw=Address(
            "UQBKDU9Ws58AyUg32EFMliW2eTNloL6wKXcWnZu-hZMiN-Do"
        ).to_str(is_user_friendly=False),
        destination_address_raw=WALLET_RAW,
        account_address_raw=WALLET_RAW,
        body_op_name="jetton_notify",
        raw_body=get_jetton_notify_raw_body(
            12_500_000, TonDepositPayload("whatever").get_memo(), in_ref=True
        ),
    )
    tonapi_rest_client_mock.blockchain.get_transaction.return_value = tonapi_tx_mock

    await tonapi_service.process_webhook_acc_tx(
        session=session,
        webhook_message=get_webhook_message(account_id=WALLET_RAW),
    )

    deposit_service.complete_usdt.assert_not_called()
    deposit_service.complete_ton.assert_not_called()
