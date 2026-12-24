from decimal import Decimal

import pytest
from httpx import AsyncClient

from src.models import User


@pytest.mark.asyncio
async def test_requires_auth_duhh(client: AsyncClient) -> None:
    response = await client.get("/v1/users/me")
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.auth
async def test_gets_user(client: AsyncClient) -> None:
    response = await client.get("/v1/users/me")
    assert response.status_code == 200

    json = response.json()

    assert "balance" in json
    assert json["balanceCurrency"] == "ton"
    assert json["owedBalance"] == 0
    assert "firstName" in json
    assert "lastName" in json
    assert "username" in json


@pytest.mark.asyncio
@pytest.mark.auth
@pytest.mark.usefixtures("balances_migrated")
async def test_excludes_owed_from_available(client: AsyncClient, user: User) -> None:
    user.balance = Decimal("7.011")
    user.owed_balance = Decimal("50.000001")
    result = (await client.get("/v1/users/me")).json()
    assert result["balanceCurrency"] == "usdt"
    assert result["balance"] == 7.011
    assert result["owedBalance"] == 50.000001
