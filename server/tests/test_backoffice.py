import json
import re
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from argon2 import PasswordHasher
from fakeredis import FakeAsyncRedis
from fastapi import Request
from freezegun import freeze_time
from redis.exceptions import ConnectionError
from sqlalchemy import select

from src.app import create_app
from src.backoffice.auth import COOKIE
from src.balance_recovery.service import apply_recovery
from src.config import Environment, settings
from src.enums import Currency
from src.kit.utils import utc_now
from src.models import BalanceCredit, BalanceRestoration, Deposit, User
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import create_ton_transaction, create_transaction

BASE = "/backoffice/"
LOGIN = BASE + "login"
LOGOUT = BASE + "logout"
HASHER = PasswordHasher(time_cost=1, memory_cost=8192)
PASSWORD_HASH = HASHER.hash("test password")


@pytest.fixture
def store() -> FakeAsyncRedis:
    return FakeAsyncRedis(decode_responses=True)


@pytest_asyncio.fixture
async def office(
    monkeypatch: pytest.MonkeyPatch, session: AsyncSession, store: FakeAsyncRedis
) -> AsyncIterator[httpx.AsyncClient]:
    # An expected HTTP error rolls back its request, not the outer test data.
    session.sync_session.join_transaction_mode = "create_savepoint"
    monkeypatch.setattr(settings, "BACKOFFICE_USERNAME", "operator")
    monkeypatch.setattr(settings, "BACKOFFICE_PASSWORD_HASH", PASSWORD_HASH)
    app = create_app()

    @app.middleware("http")
    async def resources(request: Request, call_next):
        request.state.redis = store
        request.state.async_session = session
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as client:
        yield client


def csrf(page: httpx.Response) -> str:
    match = re.search('name="csrf" value="([^"]+)"', page.text)
    assert match
    return match[1]


def chart_days(page: httpx.Response) -> list[dict]:
    match = re.search("data-activity='([^']+)'", page.text)
    assert match
    return json.loads(match[1])


async def sign_in(client: httpx.AsyncClient) -> None:
    page = await client.get(LOGIN)
    assert page.status_code == 200
    initial = client.cookies[COOKIE]
    result = await client.post(
        LOGIN,
        data={"csrf": csrf(page), "username": "operator", "password": "test password"},
    )
    assert result.status_code == 303
    assert result.headers["location"] == BASE
    assert "HttpOnly" in result.headers["set-cookie"]
    assert "Max-Age=259200;" in result.headers["set-cookie"]
    assert initial != client.cookies[COOKIE]


@pytest.mark.asyncio
async def test_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "BACKOFFICE_USERNAME", None)
    monkeypatch.setattr(settings, "BACKOFFICE_PASSWORD_HASH", None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="https://test"
    ) as client:
        assert (await client.get(BASE)).status_code == 404
    monkeypatch.setattr(settings, "BACKOFFICE_USERNAME", "operator")
    for value in (None, "invalid", HASHER.hash("")):
        monkeypatch.setattr(settings, "BACKOFFICE_PASSWORD_HASH", value)
        with pytest.raises(ValueError, match="backoffice|Backoffice"):
            create_app()


@pytest.mark.asyncio
async def test_access_and_logout(office: httpx.AsyncClient) -> None:
    denied = await office.get(BASE, headers={"Authorization": "Bearer api-token"})
    assert denied.status_code == 303
    assert denied.headers["location"] == LOGIN
    assert (await office.get(BASE + "static/style.css")).status_code == 200
    assert (await office.get(BASE + "openapi.json")).status_code == 404
    await sign_in(office)
    page = await office.get(BASE)
    assert page.status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert (
        "script-src 'none'"
        in (await office.get(LOGIN)).headers["content-security-policy"]
    )
    assert len(chart_days(page)) == 30
    assert page.headers["cache-control"] == "no-store"
    assert page.text.count("<dd>0.00 <small>GRAM</small>") == 5
    assert page.text.count("<dd>0</dd>") == 2
    token = office.cookies[COOKIE]
    assert (await office.post(LOGOUT)).status_code == 403
    assert (await office.post(LOGOUT, data={"csrf": csrf(page)})).status_code == 303
    assert COOKIE not in office.cookies
    office.cookies.set(COOKIE, token)
    assert (await office.get(BASE)).status_code == 303


@pytest.mark.asyncio
async def test_login_errors(office: httpx.AsyncClient) -> None:
    page = await office.get(LOGIN)
    assert (await office.post(LOGIN, data={"csrf": "invalid"})).status_code == 403
    data = {"csrf": csrf(page), "username": "operator", "password": "bad password"}
    for _ in range(5):
        result = await office.post(LOGIN, data=data)
        assert result.status_code == 401
        assert "Invalid username or password" in result.text
    assert (await office.post(LOGIN, data=data)).status_code == 429
    assert (await office.get(BASE)).status_code == 303


@pytest.mark.asyncio
async def test_session_unavailable(
    office: httpx.AsyncClient, store: FakeAsyncRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sign_in(office)
    monkeypatch.setattr(store, "get", AsyncMock(side_effect=ConnectionError()))
    assert (await office.get(BASE)).status_code == 503


@pytest.mark.asyncio
async def test_session_expired(
    office: httpx.AsyncClient, store: FakeAsyncRedis
) -> None:
    await sign_in(office)
    (key,) = await store.keys("backoffice:*:admin:*")
    assert await store.ttl(key) == pytest.approx(
        timedelta(days=3).total_seconds(), abs=2
    )
    await store.expire(key, 0)
    assert (await office.get(BASE)).status_code == 303


@freeze_time("2026-03-10 12:00:00")
@pytest.mark.asyncio
async def test_dashboard(
    office: httpx.AsyncClient, save_fixture: SaveFixture, session: AsyncSession
) -> None:
    start = utc_now().replace(hour=0)
    before = start - timedelta(microseconds=1)
    buyer = User(first_name="Returning", created_at=before)
    await save_fixture(buyer)
    await save_fixture(User(first_name="New", created_at=start))
    for when, amount in [
        (before, 10),
        (start, 3.50),
        (utc_now(), 2.25),
        (start + timedelta(days=1), 1),
    ]:
        purchase = await create_transaction(
            save_fixture,
            buyer,
            await create_ton_transaction(save_fixture),
            amount=amount,
        )
        purchase.created_at = when
    await session.flush()
    await sign_in(office)
    page = await office.get(BASE)
    days = chart_days(page)
    assert days[-2]["volume"] == 10
    assert days[-1]["volume"] == 5.75
    assert days[-1]["purchase_count"] == 2
    assert "Volume today</dt><dd>5.75 " in page.text
    assert "All-time volume</dt><dd>16.75 " in page.text
    assert "New users today</dt><dd>1</dd>" in page.text
    assert "Total users</dt><dd>2</dd>" in page.text


@pytest.mark.asyncio
async def test_production_mount_and_rotation(
    monkeypatch: pytest.MonkeyPatch, store: FakeAsyncRedis, session: AsyncSession
) -> None:

    monkeypatch.setattr(settings, "ENV", Environment.production)
    monkeypatch.setattr(settings, "BACKOFFICE_USERNAME", "operator")
    monkeypatch.setattr(settings, "BACKOFFICE_PASSWORD_HASH", PASSWORD_HASH)

    def mounted():
        app = create_app()
        assert not any(path.startswith(BASE) for path in app.openapi()["paths"])

        @app.middleware("http")
        async def resources(request: Request, call_next):
            request.state.async_sessionmaker = lambda: nullcontext(session)
            request.state.redis = store
            return await call_next(request)

        return httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=mounted(), base_url="https://test"
    ) as client:
        await sign_in(client)
        assert next(iter(client.cookies.jar)).secure
        assert (await client.get(BASE)).status_code == 200
        token = client.cookies[COOKIE]

    monkeypatch.setattr(
        settings, "BACKOFFICE_PASSWORD_HASH", HASHER.hash("replacement")
    )
    async with httpx.AsyncClient(
        transport=mounted(), base_url="https://test", cookies={COOKIE: token}
    ) as client:
        assert (await client.get(BASE)).status_code == 303


@freeze_time("2026-03-10 12:00:00")
@pytest.mark.asyncio
async def test_user_rankings(
    office: httpx.AsyncClient,
    save_fixture: SaveFixture,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backoffice import app, stats

    monkeypatch.setattr(app, "PAGE_SIZE", 2)
    monkeypatch.setattr(stats, "PAGE_SIZE", 2)
    users = [
        User(first_name="Alice", username="alice"),
        User(first_name="Bob"),
        User(first_name="Carol"),
    ]
    for user in users:
        await save_fixture(user)
    for index, amount, days in [(0, 3, 0), (0, 3, 0), (1, 4, 0), (2, 10, 1)]:
        purchase = await create_transaction(
            save_fixture,
            users[index],
            await create_ton_transaction(save_fixture),
            amount=amount,
        )
        purchase.created_at = utc_now() - timedelta(days=days)
    await session.flush()
    await sign_in(office)
    first = (await office.get(BASE)).text
    assert first.index("Carol") < first.index("Alice")
    assert "Bob" not in first
    assert "Next" in first
    assert "30.00%" in first
    assert "https://t.me/alice" in first
    second = (await office.get(BASE + "?page=2")).text
    assert "Bob" in second
    assert "Next" not in second
    assert f"tg://user?id={users[1].id}" in second
    today = (await office.get(BASE + "?period=today")).text
    assert today.index("Alice") < today.index("Bob")
    assert "Carol" not in today
    assert "60.00%" in today
    assert "<strong>6.00</strong>" in today


@pytest.mark.asyncio
async def test_user_balances(
    office: httpx.AsyncClient,
    save_fixture: SaveFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backoffice import app, stats

    monkeypatch.setattr(app, "PAGE_SIZE", 2)
    monkeypatch.setattr(stats, "PAGE_SIZE", 2)
    await save_fixture(User(first_name="Alice", balance=2.25))
    await save_fixture(User(first_name="Bob", balance=7.50))
    await save_fixture(User(first_name="Carol"))
    await sign_in(office)
    first = (await office.get(BASE + "?period=balance")).text
    assert "Total balance</dt><dd>9.75 " in first
    assert first.index("Bob") < first.index("7.50") < first.index("Alice")
    assert "<strong>2.25</strong>" in first
    assert "Carol" not in first
    assert "?days=30&amp;period=balance&amp;page=2#users" in first
    second = (await office.get(BASE + "?period=balance&page=2")).text
    assert "Total balance</dt><dd>9.75 " in second
    assert "Carol" in second
    assert "<strong>0.00</strong>" in second
    assert "Next" not in second


@freeze_time("2026-03-10 12:00:00")
@pytest.mark.asyncio
async def test_daily_deposits(
    office: httpx.AsyncClient, save_fixture: SaveFixture, session: AsyncSession
) -> None:
    buyer = User(first_name="Buyer")
    await save_fixture(buyer)
    today = utc_now().replace(hour=0)
    start = today - timedelta(days=6)
    for i, (when, amount, status) in enumerate(
        [
            (start - timedelta(microseconds=1), 40, DepositStatus.completed),
            (start, 12, DepositStatus.completed),
            (today, 2.50, DepositStatus.completed),
            (utc_now(), 3, DepositStatus.completed),
            (today, 10, DepositStatus.pending),
            (today, 20, DepositStatus.failed),
        ]
    ):
        await save_fixture(
            Deposit(
                user=buyer, hash=str(i), amount=amount, created_at=when, status=status
            )
        )
    await session.flush()
    await sign_in(office)
    page = await office.get(BASE + "?days=7&period=balance&page=2")
    assert "Deposits today</dt><dd>5.50 " in page.text
    assert "All-time deposits</dt><dd>57.50 " in page.text
    assert "<strong>17.50 GRAM</strong>" in page.text
    assert "?days=90&amp;period=balance&amp;page=2#activity" in page.text
    assert "?days=7&amp;period=today#users" in page.text
    days = chart_days(page)
    assert len(days) == 7
    assert days[0]["date"] == "2026-03-04"
    assert [day["deposits"] for day in days] == [12, 0, 0, 0, 0, 0, 5.5]
    assert days[-1]["deposit_count"] == 2
    assert days[-1]["date"] == "2026-03-10"
    assert len(chart_days(await office.get(BASE + "?days=90"))) == 90
    assert (await office.get(BASE + "?days=365")).status_code == 422


@pytest.mark.asyncio
@pytest.mark.usefixtures("balances_migrated")
async def test_dashboard_uses_usdt_after_migration(
    office: httpx.AsyncClient, save_fixture: SaveFixture, user: User
) -> None:
    for currency, amount in [(Currency.ton, 4), (Currency.usdt, 1)]:
        await create_transaction(
            save_fixture,
            user,
            await create_ton_transaction(save_fixture),
            currency=currency,
            amount=amount,
        )
    for i, credit in enumerate([None, 7.5]):
        await save_fixture(
            Deposit(
                user=user,
                hash=str(i),
                amount=4,
                currency=Currency.ton,
                credited_amount=credit,
                status=DepositStatus.completed,
            )
        )
    await sign_in(office)
    page = await office.get(BASE)
    # Fixture rate is 1.25. Only legacy GRAM amounts need conversion.
    assert "All-time volume</dt><dd>6.00 <small>USDT" in page.text
    assert "All-time deposits</dt><dd>12.50 <small>USDT" in page.text
    assert "<strong>6.00</strong>" in page.text
    assert chart_days(page)[-1]["deposits"] == 12.5


RECOVERY = BASE + "recovery"
ALICE = RECOVERY + "/101"


@pytest_asyncio.fixture
async def recovery_office(office, session):
    session.add_all(
        [
            User(
                id=101,
                first_name="Alice",
                username="alice_1",
                balance=Decimal("8.000001"),
            ),
            User(id=102, first_name="Bob", username="alice21", balance=Decimal(2)),
            User(id=103, first_name="Zero balance"),
        ]
    )
    await session.flush()
    await apply_recovery(
        session,
        rate=Decimal(1),
        verified={101: Decimal("8.000001"), 102: Decimal(2), 103: Decimal(0)},
        expected_owed=Decimal("10.000001"),
    )
    await sign_in(office)
    return office


def confirmation(page):
    assert page.status_code == 200
    match = re.search('name="key" value="([^"]+)"', page.text)
    assert match
    return {"csrf": csrf(page), "key": match[1]}


@pytest.mark.asyncio
async def test_recovery_access_and_inactive_state(office):
    for path in (RECOVERY, ALICE, ALICE + "/review"):
        assert (await office.get(path)).headers["location"] == LOGIN
    for action in ("preview", "confirm"):
        assert (await office.post(f"{ALICE}/{action}")).headers["location"] == LOGIN
    await sign_in(office)
    assert f'href="{RECOVERY}"' in (await office.get(BASE)).text
    page = await office.get(RECOVERY)
    assert "Recovery is not active" in page.text
    assert "script-src 'none'" in page.headers["content-security-policy"]
    assert (await office.get(ALICE)).status_code == 404


@pytest.mark.asyncio
async def test_recovery_search_and_pagination(recovery_office, monkeypatch):
    office = recovery_office
    page = await office.get(RECOVERY)
    assert "10.000001" in page.text
    assert page.text.index("Alice") < page.text.index("Bob")
    assert "Zero balance" not in page.text
    assert (await office.get(RECOVERY + "/103")).status_code == 404
    username = await office.get(RECOVERY, params={"q": "@ALICE_"})
    assert "Alice" in username.text
    assert "Bob" not in username.text
    by_id = await office.get(RECOVERY, params={"q": "102"})
    assert "Bob" in by_id.text
    assert "Alice" not in by_id.text
    assert "No matching accounts" in (await office.get(RECOVERY + "?q=%25")).text
    monkeypatch.setattr("src.backoffice.recovery.PAGE_SIZE", 1)
    first = await office.get(RECOVERY + "?q=alice&status=all")
    assert "Alice" in first.text
    assert "Bob" not in first.text
    assert "?status=all&amp;q=alice&amp;page=2#accounts" in first.text
    second = await office.get(RECOVERY + "?q=alice&status=all&page=2")
    assert "Bob" in second.text
    assert "Alice" not in second.text
    assert "Next" not in second.text


@pytest.mark.asyncio
async def test_recovery_preview_confirm_replay_and_full(
    recovery_office, session, monkeypatch
):
    office = recovery_office
    alice = await session.get(User, 101)
    alice.balance = Decimal("0.000000012345")
    await session.flush()
    page = await office.get(ALICE)
    token = csrf(page)
    assert "0.000000012345" in page.text
    preview = await office.post(
        ALICE + "/preview", data={"csrf": token, "percent": "25"}
    )
    assert "0.000000012345 → 2.000000012345" in preview.text
    assert "8.000001 → 6.000001" in preview.text
    assert await session.scalar(select(BalanceRestoration)) is None
    assert alice.owed_balance == Decimal("8.000001")
    form = confirmation(preview)
    result = await office.post(
        ALICE + "/confirm", data={**form, "amount": "8", "restored_by": "other"}
    )
    assert result.status_code == 303
    receipt = result.headers["location"]
    assert receipt.startswith(ALICE + "?receipt=")
    replay = await office.post(ALICE + "/confirm", data=form)
    assert replay.headers["location"] == receipt
    entry = (await session.scalars(select(BalanceRestoration))).one()
    assert entry.amount == 2
    assert entry.restored_by == "operator"
    assert alice.balance == Decimal("2.000000012345")
    assert alice.owed_balance == Decimal("6.000001")
    page = await office.get(receipt)
    assert f"Recorded: 2.00 USDT restored · Receipt {entry.id}" in page.text
    assert "operator" in page.text
    partial = await office.get(RECOVERY + "?status=partial")
    assert "Alice" in partial.text
    assert "Bob" not in partial.text
    assert "19.99% restored" in partial.text
    assert "8.000001" in partial.text
    assert "Alice" not in (await office.get(RECOVERY + "?status=restored")).text
    full = await office.post(ALICE + "/preview", data={"csrf": token, "percent": "100"})
    assert "6.000001 → 0.00" in full.text
    done = await office.post(
        ALICE + "/confirm", data=confirmation(full), follow_redirects=True
    )
    assert "Fully restored" in done.text
    assert "Preview restoration" not in done.text
    assert alice.owed_balance == 0
    assert alice.balance == Decimal("8.000001012345")
    assert "Alice" not in (await office.get(RECOVERY)).text
    assert "Alice" in (await office.get(RECOVERY + "?status=restored")).text
    monkeypatch.setattr("src.backoffice.recovery.PAGE_SIZE", 1)
    assert "Next" in (await office.get(ALICE)).text
    assert str(entry.id) in (await office.get(ALICE + "?page=2")).text


@pytest.mark.asyncio
async def test_recovery_invalid_previews(recovery_office, session):
    office = recovery_office
    token = csrf(await office.get(ALICE))
    for value in ("", "0", "-1", "NaN", "1e2", "inf", "8.000002", "0.0000001"):
        page = await office.post(
            ALICE + "/preview", data={"csrf": token, "amount": value}
        )
        assert page.status_code == 400
        assert 'role="alert"' in page.text
        assert 'name="key"' not in page.text
    assert await session.scalar(select(BalanceRestoration)) is None


@pytest.mark.asyncio
async def test_recovery_csrf_and_preview_binding(recovery_office, store, session):
    office = recovery_office
    token = csrf(await office.get(ALICE))
    assert (
        await office.post(ALICE + "/preview", data={"amount": "1"})
    ).status_code == 403
    form = confirmation(
        await office.post(ALICE + "/preview", data={"amount": "1", "csrf": token})
    )
    assert (
        await office.post(ALICE + "/confirm", data={**form, "csrf": "bad"})
    ).status_code == 403
    assert (await office.post(RECOVERY + "/102/confirm", data=form)).status_code == 409
    (key,) = await store.keys("*:restore:101:*")
    assert 0 < await store.ttl(key) <= 600
    await store.delete(key)
    expired = await office.post(ALICE + "/confirm", data=form)
    assert expired.status_code == 409
    assert "expired" in expired.text
    assert await session.scalar(select(BalanceRestoration)) is None


@pytest.mark.asyncio
async def test_recovery_overlapping_previews(recovery_office, session):
    office = recovery_office
    token = csrf(await office.get(ALICE))

    async def preview():
        return confirmation(
            await office.post(
                ALICE + "/preview", data={"csrf": token, "amount": "1.123456"}
            )
        )

    stale = await preview()
    alice = await session.get(User, 101)
    alice.balance = Decimal(1)
    await session.flush()
    changed = await office.post(ALICE + "/confirm", data=stale)
    assert changed.status_code == 409
    assert "Balances changed" in changed.text
    first, second = await preview(), await preview()
    assert (await office.post(ALICE + "/confirm", data=first)).status_code == 303
    assert (await office.post(ALICE + "/confirm", data=second)).status_code == 409
    assert alice.balance == Decimal("2.123456")
    assert alice.owed_balance == Decimal("6.876545")
    assert (await session.scalars(select(BalanceRestoration))).one().amount == Decimal(
        "1.123456"
    )


@pytest.mark.asyncio
async def test_recovery_preview_cannot_follow_admin_to_new_session(
    recovery_office, session
):
    office = recovery_office
    token = csrf(await office.get(ALICE))
    form = confirmation(
        await office.post(ALICE + "/preview", data={"csrf": token, "amount": "1"})
    )
    await office.post(LOGOUT, data={"csrf": token})
    await sign_in(office)
    form["csrf"] = csrf(await office.get(ALICE))
    assert (await office.post(ALICE + "/confirm", data=form)).status_code == 409
    assert await session.scalar(select(BalanceRestoration)) is None


@pytest.mark.asyncio
async def test_recovery_no_positive_debts(office, session):
    session.add(User(id=101, first_name="Alice"))
    await session.flush()
    await apply_recovery(
        session, rate=Decimal(1), verified={101: Decimal(0)}, expected_owed=Decimal(0)
    )
    await sign_in(office)
    page = await office.get(RECOVERY)
    assert "No matching accounts" in page.text
    assert "0% restored" in page.text
    assert "Alice" not in page.text


BULK = RECOVERY + "/bulk"


@pytest.mark.asyncio
async def test_bulk_requires_admin_and_recovery(office):
    assert (await office.get(BULK)).headers["location"] == LOGIN
    for action in ["preview", "confirm"]:
        assert (await office.post(f"{BULK}/{action}")).headers["location"] == LOGIN
    await sign_in(office)
    assert (await office.get(BULK)).status_code == 404


@pytest.mark.asyncio
async def test_bulk_fixed_and_percentage(recovery_office, session, monkeypatch):
    client = recovery_office
    assert f'href="{BULK}"' in (await client.get(RECOVERY + "?q=101")).text
    alice = await session.get(User, 101)
    alice.balance = Decimal("0.000000012345")
    await session.flush()
    monkeypatch.setattr("src.backoffice.bulk.PAGE_SIZE", 1)
    token = csrf(await client.get(BULK))
    preview = await client.post(
        BULK + "/preview", data={"csrf": token, "mode": "budget", "value": "5"}
    )
    form = confirmation(preview)
    assert "Alice" in preview.text
    assert "Bob" not in preview.text
    assert "Confirm distribution · 5.00 USDT" in preview.text
    assert "Next" in preview.text
    second = await client.get(BULK + "/preview/" + form["key"] + "?page=2")
    assert "Bob" in second.text
    assert confirmation(second) == form
    assert await session.scalar(select(BalanceRestoration)) is None
    assert (await client.post(BULK + "/confirm", data=form)).status_code == 400
    form.update(funded="yes", mode="percent", value="100", restored_by="mallory")
    response = await client.post(BULK + "/confirm", data=form)
    assert response.status_code == 303
    receipt = response.headers["location"]
    assert receipt == BULK + "/receipts/" + form["key"]
    assert (await client.post(BULK + "/confirm", data=form)).headers[
        "location"
    ] == receipt
    assert "Recorded by operator" in (await client.get(receipt)).text
    assert "Bob" in (await client.get(receipt + "?page=2")).text
    assert receipt in (await client.get(ALICE)).text
    await session.refresh(alice)
    assert alice.balance == Decimal("4.000000012345")
    assert alice.owed_balance == Decimal("4.000001")
    entries = (
        await session.scalars(
            select(BalanceRestoration).order_by(BalanceRestoration.user_id)
        )
    ).all()
    assert [(e.user_id, e.amount) for e in entries] == [(101, 4), (102, 1)]
    assert all(str(e.batch_id) == form["key"] for e in entries)
    assert await session.scalar(select(Deposit)) is None
    remaining = confirmation(
        await client.post(
            BULK + "/preview", data={"csrf": token, "mode": "percent", "value": "100"}
        )
    )
    final = await client.post(
        BULK + "/confirm", data={**remaining, "funded": "yes"}, follow_redirects=True
    )
    assert "100.00%" in final.text
    assert "5.000001 → 0.00" in final.text
    assert "No outstanding balances" in (await client.get(BULK)).text
    assert receipt in (await client.get(BULK + "?page=2")).text
    assert "100.00% restored" in (await client.get(RECOVERY)).text


@pytest.mark.asyncio
async def test_bulk_invalid_or_stale_previews(recovery_office, session, store):
    client = recovery_office
    token = csrf(await client.get(BULK))
    data = {"mode": "percent", "value": "20"}
    assert (await client.post(BULK + "/preview", data=data)).status_code == 403
    data["csrf"] = token
    for value in ("NaN", "inf", "0", "101", "0.0000001", "-10", "1e1", ""):
        page = await client.post(BULK + "/preview", data={**data, "value": value})
        assert page.status_code == 400
        assert 'name="key"' not in page.text

    async def preview():
        return {
            **confirmation(await client.post(BULK + "/preview", data=data)),
            "funded": "yes",
        }

    form = await preview()
    assert (
        await client.post(BULK + "/confirm", data={**form, "csrf": "wrong"})
    ).status_code == 403
    (key,) = await store.keys("*:bulk:*")
    assert 0 < await store.ttl(key) <= 600
    await store.delete(key)
    assert (await client.post(BULK + "/confirm", data=form)).status_code == 409
    form = await preview()
    bob = await session.get(User, 102)
    bob.balance = Decimal("1.00000001")
    await session.flush()
    stale = await client.post(BULK + "/confirm", data=form)
    assert stale.status_code == 409
    assert "Balances changed" in stale.text
    form = await preview()
    await client.post(LOGOUT, data={"csrf": token})
    await sign_in(client)
    form["csrf"] = csrf(await client.get(BULK))
    assert (await client.post(BULK + "/confirm", data=form)).status_code == 409
    assert await session.scalar(select(BalanceRestoration)) is None


@pytest.mark.asyncio
async def test_review_legacy_sources(office, save_fixture, session):
    user = User(id=101, first_name="Sample", balance=Decimal("4181974610.472"))
    await save_fixture(user)
    chain = await create_ton_transaction(
        save_fixture, amount=1, hash="review-chain-hash"
    )
    chain.nano_amount = 4_181_974_611_472_000_000
    chain.to_address = "0:" + "1" * 64
    await save_fixture(
        Deposit(
            user=user,
            amount=4181974611.472,
            hash="private-ref",
            ton_transaction=chain,
            status=DepositStatus.completed,
        )
    )
    await create_transaction(
        save_fixture,
        user,
        await create_ton_transaction(save_fixture),
        amount=1,
        currency=Currency.ton,
    )
    await apply_recovery(
        session,
        rate=Decimal("1.25"),
        verified={101: user.balance},
        expected_owed=Decimal("5227468263.09"),
    )
    await sign_in(office)
    page = await office.get(ALICE + "/review")
    assert page.status_code == 200
    assert "4,181,974,610.472 GRAM × 1.25 USDT/GRAM" in page.text
    assert "5,227,468,263.09 USDT" in page.text
    assert page.text.count("4,181,974,611.472") == 3
    assert "review-chain-hash" in page.text
    assert "private-ref" not in page.text
    assert "Different from current wallet" in page.text
    assert "Snapshot minus net activity (GRAM)</dt><dd>0.00" in page.text
    assert "Confirm restoration" not in page.text
    assert user.balance == 0
    assert user.owed_balance == Decimal("5227468263.09")


@pytest.mark.asyncio
async def test_review_separates_accounts_and_usdt(
    recovery_office, session, save_fixture, monkeypatch
):
    monkeypatch.setattr("src.backoffice.recovery_review.PAGE_SIZE", 1)
    user = await session.get(User, 101)
    for i, fields in enumerate(
        [
            {"amount": 2},
            {"amount": 3},
            {"amount": 40, "credited_amount": 70},
            {"amount": 50, "currency": Currency.usdt},
            {"amount": 60, "user_id": 102},
            {"amount": 70, "status": DepositStatus.pending},
        ]
    ):
        data = {
            "user_id": 101,
            "hash": str(i),
            "status": DepositStatus.completed,
            **fields,
        }
        await save_fixture(Deposit(**data))
    await create_transaction(
        save_fixture,
        user,
        await create_ton_transaction(save_fixture),
        amount=200,
        currency=Currency.usdt,
    )
    assert ALICE + "/review" in (await recovery_office.get(RECOVERY)).text
    page = await recovery_office.get(ALICE + "/review")
    assert page.status_code == 200
    assert "Recorded deposits (GRAM)</dt><dd>5.00" in page.text
    assert "Snapshot minus net activity (GRAM)</dt><dd>3.000001" in page.text
    assert "<td>3.00</td>" in page.text
    assert "Missing" in page.text
    assert "?page=2#deposits" in page.text
    page = await recovery_office.get(ALICE + "/review?page=2")
    assert "<td>2.00</td>" in page.text
    assert "Next" not in page.text
    assert (await recovery_office.get(RECOVERY + "/103/review")).status_code == 404


@pytest.mark.asyncio
async def test_review_reconciles_service_fees(recovery_office, session, save_fixture):
    user = await session.get(User, 101)
    purchase = await create_transaction(
        save_fixture, user, await create_ton_transaction(save_fixture), amount=1
    )
    purchase.commission_from_owed = Decimal("0.01")
    user.owed_balance -= purchase.commission_from_owed
    await session.flush()
    page = await recovery_office.get(ALICE + "/review")
    assert "Applied to service fees: 0.01 USDT" in page.text
    assert "does not reconcile" not in page.text
    user.owed_balance -= Decimal("0.01")
    await session.flush()
    page = await recovery_office.get(ALICE + "/review")
    assert "does not reconcile" in page.text


CREDITS = BASE + "credits"


@pytest.mark.asyncio
async def test_credit_access_and_migration(office):
    assert (await office.get(CREDITS)).headers["location"] == LOGIN
    for action in ("preview", "confirm"):
        assert (await office.post(f"{CREDITS}/{action}")).headers["location"] == LOGIN
    await sign_in(office)
    form = {"csrf": csrf(await office.get(CREDITS)), "user_id": "101", "amount": "1"}
    assert (await office.post(CREDITS + "/preview", data=form)).status_code == 409


@pytest.mark.asyncio
async def test_credit_receipt_and_retry(recovery_office, session):
    office = recovery_office
    assert f"{CREDITS}?user_id=103" in (await office.get(BASE + "?period=balance")).text
    page = await office.get(CREDITS + "?user_id=101")
    assert 'value="101"' in page.text
    form = {"csrf": csrf(page), "user_id": "101", "amount": "5.000001"}
    preview = await office.post(CREDITS + "/preview", data=form)
    assert "Alice" in preview.text
    assert "0.00 → 5.000001" in preview.text
    assert not await session.scalar(select(BalanceCredit))
    confirm = confirmation(preview)
    assert (
        await office.post(CREDITS + "/confirm", data={"key": confirm["key"]})
    ).status_code == 403
    for _ in range(2):
        result = await office.post(
            CREDITS + "/confirm", data={**confirm, "amount": "50", "user_id": "102"}
        )
        assert result.status_code == 303
        assert (
            "Added 5.000001 USDT to user 101"
            in (await office.get(result.headers["location"])).text
        )
    entry = (await session.scalars(select(BalanceCredit))).one()
    user = await session.get(User, 101)
    assert entry.credited_by == "operator"
    assert entry.balance_before == 0
    assert user.balance == entry.balance_after == Decimal("5.000001")
    assert user.owed_balance == Decimal("8.000001")
    assert not await session.scalar(select(Deposit))


@pytest.mark.asyncio
async def test_credit_validation_and_stale_preview(recovery_office, session):
    office = recovery_office
    url = CREDITS + "/preview"
    token = csrf(await office.get(CREDITS))
    form = {"user_id": "103", "amount": "1"}
    assert (await office.post(url, data=form)).status_code == 403
    form["csrf"] = token
    for value in ("-1", "0", "NaN", "1e3", "1.0000001"):
        assert (
            await office.post(url, data={**form, "amount": value})
        ).status_code == 400
    assert (await office.post(url, data={**form, "user_id": "999"})).status_code == 400
    confirm = confirmation(await office.post(url, data=form))
    user = await session.get(User, 103)
    user.balance = Decimal("0.00000001")
    await session.flush()
    assert (await office.post(CREDITS + "/confirm", data=confirm)).status_code == 409
    assert not await session.scalar(select(BalanceCredit))
