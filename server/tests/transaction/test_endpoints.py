from decimal import Decimal

import pytest
from httpx import AsyncClient

from src.enums import Currency
from src.kit.utils import utc_now
from src.models import User
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_ton_transaction, create_transaction


@pytest.mark.asyncio
async def test_gets_stats_requires_auth(client: AsyncClient) -> None:
    response = await client.get("/v1/transactions/stats")
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.auth
async def test_gets_stats(client: AsyncClient) -> None:
    response = await client.get("/v1/transactions/stats")
    assert response.status_code == 200

    json = response.json()

    assert "totalSpend" in json
    assert "starsTotalSpend" in json
    assert "premiumTotalSpend" in json


@pytest.mark.asyncio
@pytest.mark.auth
async def test_get_chart_data(client: AsyncClient) -> None:
    response = await client.get("/v1/transactions/chart")
    assert response.status_code == 200

    json = response.json()

    assert isinstance(json, list)
    assert len(json) == 90

    assert json[-1]["starsSpend"] == 0
    assert json[-1]["premiumSpend"] == 0
    assert json[-1]["date"] == utc_now().date().isoformat()


@pytest.mark.asyncio
@pytest.mark.auth
@pytest.mark.parametrize("currency", list(Currency))
async def test_transaction_currency(
    save_fixture: SaveFixture, client: AsyncClient, user: User, currency: Currency
) -> None:
    ton_transaction = await create_ton_transaction(save_fixture, hash="mySuperHashik")
    purchase = await create_transaction(
        save_fixture, user=user, ton_transaction=ton_transaction, currency=currency
    )
    if currency == Currency.usdt:
        purchase.commission_from_owed = Decimal("0.000001")
        await save_fixture(purchase)

    response = await client.get("/v1/transactions")
    assert response.status_code == 200

    json = response.json()

    assert json["items"][0]["currency"] == currency.value
    assert json["items"][0]["amount"] == purchase.amount
    assert json["items"][0]["commissionFromOwed"] == (
        0.000001 if currency == Currency.usdt else 0
    )
    assert json["items"][0]["tonTransaction"]["hash"] == "mySuperHashik"
