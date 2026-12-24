from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from scripts.pre_deploy import parse_inputs, recover
from src.app import create_app
from src.config import settings
from src.exceptions import BadRequest
from src.models import BalanceMigration, BalanceSnapshot, User
from src.postgres import AsyncSession
from tests.balance_recovery.test_service import ORIGINAL, TOTAL, seed

# Generated with recovery-confirm.html from ORIGINAL, in reverse order, rate 1.250.
APPROVAL = (
    "APPLY:2.500002:7ab52fff508bf9520364d3502638cae5281fd80b654ff0667b4eb2371cc855cd"
)


@pytest.mark.parametrize(
    ("rate", "approval"),
    [
        (None, APPROVAL),
        ("", None),
        ("0", None),
        ("-1", None),
        ("NaN", None),
        ("1.00000000001", None),
        ("1", ""),
        ("1", "true"),
        ("1", "APPLY:2.500002:bad"),
    ],
)
def test_invalid_deployment_settings(rate, approval):
    with pytest.raises(ValueError, match="FRAG_RECOVERY_"):
        parse_inputs(rate, approval)


@pytest.mark.asyncio
async def test_rate_only_previews_no_ledger_writes(session: AsyncSession):
    await seed(session)
    result = await recover(session, *parse_inputs("1.25", None))
    assert "PREVIEW ONLY" in result
    assert "2.500002 USDT" in result
    assert "APPLY:" not in result
    assert (
        dict((await session.execute(select(User.id, User.balance))).all()) == ORIGINAL
    )
    assert await session.scalar(select(BalanceMigration)) is None
    assert await session.scalar(select(BalanceSnapshot)) is None


@pytest.mark.asyncio
async def test_confirm_restarts_preserve_later_deposits(session: AsyncSession):
    await seed(session)
    inputs = parse_inputs("1.2500", APPROVAL)
    assert "RECOVERY COMMITTED" in await recover(session, *inputs)
    assert await session.scalar(select(func.sum(User.balance))) == 0
    assert await session.scalar(select(func.sum(User.owed_balance))) == TOTAL
    user = await session.get_one(User, 101)
    user.balance = Decimal("5.1")
    await session.flush()
    assert "ALREADY COMMITTED" in await recover(session, *inputs)
    assert await session.scalar(select(func.sum(User.balance))) == Decimal("5.1")
    assert await session.scalar(select(func.count()).select_from(BalanceMigration)) == 1
    with pytest.raises(ValueError, match="different mode or rate"):
        await recover(session, *parse_inputs("1.5", APPROVAL))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rate", "ledger", "total"])
async def test_changes_block_cutover(session: AsyncSession, change: str):
    await seed(session)
    if change == "ledger":
        a = await session.get_one(User, 101)
        b = await session.get_one(User, 102)
        a.balance, b.balance = b.balance, a.balance
        await session.flush()
    approval = (
        APPROVAL.replace("2.500002", "2.500001") if change == "total" else APPROVAL
    )
    inputs = parse_inputs("1.249" if change == "rate" else "1.25", approval)
    with pytest.raises(BadRequest, match="differs"):
        await recover(session, *inputs)
    assert await session.scalar(select(BalanceMigration)) is None
    assert await session.scalar(select(func.sum(User.owed_balance))) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rate", "approval"), [("1.25", None), ("1.25", APPROVAL), (None, APPROVAL)]
)
async def test_maintenance_no_app_routes(monkeypatch, rate, approval):
    monkeypatch.setattr(settings, "RECOVERY_RATE", rate)
    monkeypatch.setattr(settings, "RECOVERY_CONFIRM", approval)
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (await client.get("/healthz")).json() == {"status": "maintenance"}
        assert (await client.get("/openapi.json")).status_code == 503
        assert (await client.post("/backoffice/recovery")).status_code == 503
