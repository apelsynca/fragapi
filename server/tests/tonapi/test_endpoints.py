import pytest
from fastapi import Request
from httpx import AsyncClient
from pytest_mock import MockerFixture
from pytonapi.rest.models import ComputePhase, ComputeSkipReason
from sqlalchemy import select
from ton_core import Address, to_nano

from src.auth.middlewares import get_auth_subject
from src.auth.models import is_anonymous
from src.config import settings
from src.deposit.ton_payload import TonDepositPayload
from src.enums import Currency
from src.models import Deposit, TonTransaction, User
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession
from src.tonapi.service import tonapi
from tests.deposit.conftest import create_deposit
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_tonapi_transaction_mock
from tests.tonapi.helpers import get_jetton_notify_raw_body

WEBHOOK = "/v1/tonapi/webhook"
TOKEN = "test-webhook-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WALLET_RAW = Address(settings.TON_ADDRESS).to_str(is_user_friendly=False)
OTHER_WALLET = "0:" + "ab" * 32
TX_HASH = "ef" * 32
EVENT = {
    "event_type": "account_tx",
    "account_id": WALLET_RAW,
    "lt": 100_000_000_000_001,
    "tx_hash": TX_HASH,
}


@pytest.fixture(autouse=True)
def webhook_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "TONAPI_WEBHOOK_SECRET_TOKEN", TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization", [None, "Bearer", "Bearer wrong", f"Basic {TOKEN}", TOKEN]
)
async def test_requires_webhook_token(
    client: AsyncClient, mocker: MockerFixture, authorization: str | None
) -> None:
    process = mocker.patch.object(tonapi, "process_webhook_acc_tx")
    headers = {"Authorization": authorization} if authorization else {}
    response = await client.post(WEBHOOK, headers=headers, json=EVENT)

    assert response.status_code == 401
    process.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_authorization_rejected(
    client: AsyncClient, mocker: MockerFixture
) -> None:
    process = mocker.patch.object(tonapi, "process_webhook_acc_tx")
    headers = [("Authorization", f"Bearer {TOKEN}"), ("Authorization", "Bearer wrong")]
    response = await client.post(WEBHOOK, headers=headers, json=EVENT)

    assert response.status_code == 401
    process.assert_not_called()


@pytest.mark.asyncio
async def test_missing_secret_fails_closed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    monkeypatch.setattr(settings, "TONAPI_WEBHOOK_SECRET_TOKEN", "")
    process = mocker.patch.object(tonapi, "process_webhook_acc_tx")
    response = await client.post(WEBHOOK, headers=AUTH, json=EVENT)

    assert response.status_code == 401
    process.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_secret_is_not_a_user_token(
    session: AsyncSession, mocker: MockerFixture
) -> None:
    lookup = mocker.spy(session, "scalar")
    request = Request(
        {
            "type": "http",
            "path": WEBHOOK,
            "headers": [(b"authorization", AUTH["Authorization"].encode())],
        }
    )
    assert is_anonymous(await get_auth_subject(request, session))
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_response_200_even_if_wrong_event_type(client: AsyncClient) -> None:
    response = await client.post(
        WEBHOOK, headers=AUTH, json={**EVENT, "event_type": "unknown"}
    )
    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("destination", "account", "credited"),
    [
        (settings.TON_ADDRESS, WALLET_RAW, True),
        (OTHER_WALLET, WALLET_RAW, False),
        (WALLET_RAW, OTHER_WALLET, False),
        (None, WALLET_RAW, False),
        ("malformed", WALLET_RAW, False),
    ],
)
async def test_only_credit_transfers_to_our_wallet(
    client: AsyncClient,
    session: AsyncSession,
    save_fixture: SaveFixture,
    user: User,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    destination: str | None,
    account: str,
    credited: bool,
) -> None:
    deposit = await create_deposit(save_fixture, user, amount=2)
    tx = create_tonapi_transaction_mock(
        hash=TX_HASH,
        value=to_nano(deposit.amount),
        source_address_raw=OTHER_WALLET,
        destination_address_raw=destination,
        account_address_raw=account,
        comment=TonDepositPayload(deposit.hash).get_memo(),
    )
    mocker.patch.object(tonapi, "get_blockchain_transaction", return_value=tx)
    mocker.patch("src.tonapi.service.asyncio.sleep")
    notify = mocker.patch("src.deposit.service.enqueue_new_deposit_admin_log_task")

    response = await client.post(WEBHOOK, headers=AUTH, json=EVENT)

    assert response.status_code == 200
    await session.flush()
    saved = await session.get(Deposit, deposit.id)
    assert saved is not None
    transaction = await session.scalar(
        select(TonTransaction).where(TonTransaction.hash == TX_HASH)
    )
    if credited:
        assert transaction is not None
        assert saved.ton_transaction_id == transaction.id
        assert saved.status == DepositStatus.completed
        assert saved.user.balance == deposit.amount
        replay = await client.post(WEBHOOK, headers=AUTH, json={**EVENT, "lt": 1})
        assert replay.status_code == 200
        assert (
            await session.scalar(select(User.balance).where(User.id == saved.user_id))
            == deposit.amount
        )
        notify.assert_called_once()
    else:
        assert transaction is None
        assert saved.ton_transaction_id is None
        assert saved.status == DepositStatus.pending
        assert saved.user.balance == 0
        notify.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flag", ["bounced", "aborted", "failed", "mismatch", "missing_source"]
)
async def test_invalid_transfers_are_not_recorded(client, mocker, flag):
    tx = create_tonapi_transaction_mock(
        hash=TX_HASH,
        destination_address_raw=WALLET_RAW,
        source_address_raw=OTHER_WALLET,
    )
    if flag == "missing_source":
        tx.in_msg.source = None
    tx.in_msg.bounced = flag == "bounced"
    tx.aborted = flag == "aborted"
    tx.success = flag != "failed"
    if flag == "mismatch":
        tx.hash = "01" * 32
    mocker.patch.object(tonapi, "get_blockchain_transaction", return_value=tx)
    mocker.patch("src.tonapi.service.asyncio.sleep")
    create = mocker.patch(
        "src.tonapi.service.ton_transaction_service.create_as_tonapi_internal"
    )
    response = await client.post(WEBHOOK, headers=AUTH, json=EVENT)
    assert response.status_code == 200
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_provider_outage(client, mocker):
    mocker.patch.object(
        tonapi, "get_blockchain_transaction", side_effect=TimeoutError()
    )
    mocker.patch("src.tonapi.service.asyncio.sleep")
    response = await client.post(WEBHOOK, headers=AUTH, json=EVENT)
    assert response.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "wrong_wallet",
        "wrong_amount",
        "wrong_memo",
        "bounced",
        "other_skip",
        "ton",
    ],
)
async def test_one_nanoton_usdt_notification(
    client,
    session,
    save_fixture,
    user,
    balances_migrated,
    usdt_jetton_wallet_address,
    mocker,
    case,
):
    deposit = await create_deposit(
        save_fixture,
        user,
        amount=2,
        currency=Currency.ton if case == "ton" else Currency.usdt,
    )
    memo = TonDepositPayload(deposit.hash).get_memo()
    tx = create_tonapi_transaction_mock(
        hash=TX_HASH,
        success=False,
        value=1,
        source_address_raw=OTHER_WALLET
        if case == "wrong_wallet"
        else usdt_jetton_wallet_address.to_str(is_user_friendly=False),
        destination_address_raw=WALLET_RAW,
        body_op_name="jetton_notify",
        raw_body=get_jetton_notify_raw_body(
            2_000_001 if case == "wrong_amount" else 2_000_000,
            "unrelated" if case == "wrong_memo" else memo,
            in_ref=True,
        ),
    )
    tx.in_msg.bounce = False
    tx.in_msg.bounced = case == "bounced"
    tx.in_msg.op_code = "0x7362d09c"
    tx.aborted = True
    tx.compute_phase = ComputePhase(
        skipped=True,
        skip_reason=ComputeSkipReason.cskip_bad_state
        if case == "other_skip"
        else ComputeSkipReason.cskip_no_gas,
    )
    if case == "ton":
        tx.in_msg.decoded_op_name = "text_comment"
        tx.in_msg.decoded_body = {"text": memo}
        tx.in_msg.op_code = "0x00000000"
        tx.in_msg.raw_body = None
    mocker.patch.object(tonapi, "get_blockchain_transaction", return_value=tx)
    mocker.patch("src.tonapi.service.asyncio.sleep")
    notify = mocker.patch("src.deposit.service.enqueue_new_deposit_admin_log_task")

    for _ in range(2):
        response = await client.post(WEBHOOK, headers=AUTH, json=EVENT)
        assert response.status_code == 200
    saved = await session.get(Deposit, deposit.id)
    if case == "valid":
        assert saved.status == DepositStatus.completed
        assert saved.user.balance == saved.credited_amount == 2
        assert saved.ton_transaction_id is not None
        notify.assert_called_once()
    else:
        assert saved.status == DepositStatus.pending
        assert saved.user.balance == 0
        assert saved.ton_transaction_id is None
        notify.assert_not_called()
