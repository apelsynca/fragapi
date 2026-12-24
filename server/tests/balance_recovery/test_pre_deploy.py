from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from scripts.pre_deploy import parse_rate, recover
from src.app import create_app
from src.config import settings
from src.exceptions import BadRequest
from src.models import BalanceMigration, BalanceSnapshot, User
from src.postgres import AsyncSession
from tests.balance_recovery.test_service import ORIGINAL, TOTAL, seed


def test_unset_rate_disables_recovery():
    assert parse_rate(None) is None


@pytest.mark.parametrize(
    "rate",
    [
        "",
        "0",
        "-1",
        "NaN",
        "1.00000000001",
        "1e3",
        "1,25",
        "true",
        "1000000000000000000",
    ],
)
def test_invalid_deployment_settings(rate):
    with pytest.raises(ValueError, match="FRAG_RECOVERY_RATE"):
        parse_rate(rate)


@pytest.mark.asyncio
async def test_rate_only_converts_and_restarts_preserve_later_deposits(
    session: AsyncSession,
):
    await seed(session)
    rate = parse_rate("1.2500")
    assert rate == Decimal("1.25")
    result = await recover(session, rate)
    assert "RECOVERY COMMITTED" in result
    assert "2.500002 USDT" in result
    snapshots = (
        await session.execute(
            select(BalanceSnapshot.user_id, BalanceSnapshot.original_ton)
        )
    ).all()
    assert dict(snapshots) == ORIGINAL
    assert await session.scalar(select(func.sum(User.balance))) == 0
    assert await session.scalar(select(func.sum(User.owed_balance))) == TOTAL
    user = await session.get_one(User, 101)
    user.balance = Decimal("5.1")
    await session.flush()
    assert "ALREADY COMMITTED" in await recover(session, rate)
    assert await session.scalar(select(func.sum(User.balance))) == Decimal("5.1")
    assert await session.scalar(select(func.count()).select_from(BalanceMigration)) == 1
    with pytest.raises(ValueError, match="different mode or rate"):
        await recover(session, Decimal("1.5"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"), [("balance", Decimal(-1)), ("owed_balance", Decimal(1))]
)
async def test_invalid_database_blocks_rate_only_recovery(
    session: AsyncSession, field, value
):
    await seed(session)
    user = await session.get_one(User, 101)
    setattr(user, field, value)
    await session.flush()
    with pytest.raises(BadRequest, match="Invalid balance or existing debt"):
        await recover(session, Decimal("1.25"))
    assert await session.scalar(select(BalanceMigration)) is None
    assert await session.scalar(select(BalanceSnapshot)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", ["1.25", ""])
async def test_maintenance_no_app_routes(monkeypatch, rate):
    monkeypatch.setattr(settings, "RECOVERY_RATE", rate)
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (await client.get("/healthz")).json() == {"status": "maintenance"}
        assert (await client.get("/openapi.json")).status_code == 503
        assert (await client.post("/backoffice/recovery")).status_code == 503


@pytest.mark.parametrize(
    "password", ["pass#word/?@:", "literal%20value", "percent%plus+"]
)
def test_deployment_credentials_round_trip(monkeypatch, password):
    from sqlalchemy.engine import make_url

    from scripts.db import get_config

    monkeypatch.setattr(settings, "POSTGRES_PWD", password)
    assert make_url(settings.get_postgres_dsn("asyncpg")).password == password
    assert make_url(get_config().get_main_option("sqlalchemy.url")).password == password
