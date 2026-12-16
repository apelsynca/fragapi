import re
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from argon2 import PasswordHasher
from fakeredis import FakeAsyncRedis
from fastapi import Request
from freezegun import freeze_time
from redis.exceptions import ConnectionError

from src.app import create_app
from src.backoffice.auth import COOKIE
from src.config import Environment, settings
from src.kit.utils import utc_now
from src.models import User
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
    assert page.headers["cache-control"] == "no-store"
    assert page.text.count("<dd>0.00 <small>TON</small>") == 2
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
    assert 0 < await store.ttl(key) <= 8 * 3600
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
