import pytest
from httpx import AsyncClient
from pytest_mock import MockerFixture
from ton_core import Address, to_nano

from src.config import settings
from src.deposit.service import USDT_DEPOSIT_TON_AMOUNT
from src.kit.jetton import cell_from_raw_body, parse_jetton_transfer
from src.models import User
from tests.deposit.conftest import create_deposit
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_ton_transaction

pytestmark = pytest.mark.usefixtures("balances_migrated")


@pytest.mark.asyncio
@pytest.mark.auth
@pytest.mark.parametrize("amount", [0.5, 1, 3.22, 1.235, 999, 100])
async def test_ton_deposit_right_data(client: AsyncClient, amount: float) -> None:
    response = await client.post("/v1/deposits/ton", params={"amount": amount})

    assert response.status_code == 200
    json = response.json()

    assert json["amount"] == str(to_nano(amount))
    assert json["address"] == settings.TON_ADDRESS
    assert "payload" in json


@pytest.mark.asyncio
@pytest.mark.auth
async def test_list_deposits(
    save_fixture: SaveFixture, client: AsyncClient, user: User
) -> None:
    await create_deposit(save_fixture, user=user, amount=5.25, completed=False)
    await create_deposit(save_fixture, user=user, amount=5.25, completed=True)

    response = await client.get("/v1/deposits/")
    assert response.status_code == 200

    json = response.json()

    assert "items" in json
    assert "pagination" in json

    assert len(json["items"]) == 1
    item = json["items"][0]

    assert item["amount"] == 5.25
    assert item["currency"] == "ton"
    assert item["creditedAmount"] == 5.25
    assert item["createdAt"] is not None
    assert item["status"] == "completed"
    assert item["tonTransaction"] is None


@pytest.mark.asyncio
@pytest.mark.auth
async def test_list_deposits_also_gives_tx_hash_if_present(
    save_fixture: SaveFixture, user: User, client: AsyncClient
) -> None:
    transaction = await create_ton_transaction(
        save_fixture, amount=5.25, hash="MyTxHash"
    )
    await create_deposit(
        save_fixture,
        user=user,
        amount=5.25,
        ton_transaction=transaction,
        completed=True,
    )

    response = await client.get("/v1/deposits/")
    assert response.status_code == 200

    json = response.json()

    item = json["items"][0]

    assert item["tonTransaction"]["hash"] == "MyTxHash"
    assert item["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.auth
async def test_usdt_deposit_right_data(client: AsyncClient) -> None:
    response = await client.post("/v1/deposits/usdt", params={"amount": 12.5})

    assert response.status_code == 200

    json = response.json()
    assert json["amount"] == "12500000"
    assert json["destination"] == settings.TON_ADDRESS
    assert json["jettonMasterAddress"] == settings.USDT_MASTER_ADDRESS
    assert "payload" in json


@pytest.mark.asyncio
@pytest.mark.auth
async def test_usdt_memo_deposit_right_data(client: AsyncClient) -> None:
    response = await client.post("/v1/deposits/usdt/memo", params={"amount": 3})

    assert response.status_code == 200

    json = response.json()
    assert json["amount"] == 3
    assert json["address"] == settings.TON_ADDRESS
    assert json["memo"].startswith("FragAPI top-up")


@pytest.mark.asyncio
@pytest.mark.auth
async def test_web_usdt_tonconnect(client: AsyncClient, mocker: MockerFixture) -> None:
    options = (await client.get("/v1/deposits/options")).json()
    assert options["minTon"] == settings.MIN_TON_DEPOSIT_AMOUNT
    assert options["minUsdt"] == settings.MIN_USDT_DEPOSIT_AMOUNT
    owner = "0:" + "a" * 64
    wallet = Address("0:" + "b" * 64)
    mocker.patch("src.wallet.usdt.create_toncenter")
    resolve = mocker.patch(
        "src.wallet.usdt.get_wallet_address_get_method", return_value=wallet
    )
    response = await client.post(
        "/v1/deposits/usdt/tonconnect", params={"amount": "2.000001", "owner": owner}
    )
    assert response.status_code == 200
    assert resolve.await_args.kwargs["owner_address"] == Address(owner)
    assert resolve.await_args.kwargs["address"] == settings.USDT_MASTER_ADDRESS
    message = response.json()
    assert Address(message["address"]) == wallet
    assert (
        int(message["amount"])
        == USDT_DEPOSIT_TON_AMOUNT
        == to_nano(options["usdtGasTon"])
    )
    transfer = parse_jetton_transfer(cell_from_raw_body(message["payload"]))
    assert transfer.amount == 2_000_001
    assert transfer.destination == Address(settings.TON_ADDRESS)
    assert transfer.response_address == Address(owner)
    assert transfer.forward_amount > 0


@pytest.mark.asyncio
@pytest.mark.auth
async def test_invalid_owner(client: AsyncClient, mocker: MockerFixture) -> None:
    resolve = mocker.patch("src.deposit.service.resolve_usdt_wallet")
    response = await client.post(
        "/v1/deposits/usdt/tonconnect", params={"amount": 2, "owner": "invalid"}
    )
    assert response.status_code in (400, 422)
    resolve.assert_not_called()


@pytest.mark.asyncio
async def test_web_usdt_requires_session(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/deposits/usdt/tonconnect", params={"amount": 2, "owner": "0:" + "a" * 64}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.auth
async def test_no_approved_route_disables_only_ton(client, monkeypatch):
    monkeypatch.setattr(settings, "STONFI_ROUTES", [])
    assert not (await client.get("/v1/deposits/options")).json()["tonEnabled"]
    for path in ("ton", "ton/memo"):
        assert (await client.post(f"/v1/deposits/{path}?amount=2")).status_code == 503
    assert (await client.post("/v1/deposits/usdt?amount=2")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.auth
async def test_ton_disabled_without_verified_routes(client, monkeypatch):
    params = {"amount": 10}
    monkeypatch.setattr(settings, "STONFI_ROUTES", [])
    for suffix in ("ton", "ton/memo"):
        response = await client.post("/v1/deposits/" + suffix, params=params)
        assert response.status_code == 503
    response = await client.post("/v1/deposits/usdt", params=params)
    assert response.status_code == 200
