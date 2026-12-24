import pytest
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest_mock import MockerFixture

from src.auth.models import AuthSubject
from src.auth.scope import Scope
from src.config import settings
from src.deposit.endpoints import router
from src.deposit.service import deposit
from src.exception_handlers import add_exception_handlers
from src.exceptions import BadRequest, FragError
from src.models import User
from src.stonfi.client import StonfiError, stonfi_client
from tests.stonfi.test_swap import get_simulation

pytestmark = pytest.mark.asyncio


async def test_quote_net_of_gas_and_short_cache(mocker: MockerFixture) -> None:
    simulation = get_simulation(2)
    simulate = mocker.patch.object(
        stonfi_client, "simulate_ton_to_usdt", return_value=simulation
    )
    async with FakeAsyncRedis() as redis:
        quote = await deposit.quote_ton(redis, 1)
        assert quote.model_dump(by_alias=True) == {
            "amount": 1,
            "exchangeRate": 1.24718,
            "estimatedAmount": 1.24718,
            "estimatedFee": 0.055562,
            "estimatedCredit": 1.191618,
        }
        assert await deposit.quote_ton(redis, 1) == quote
        simulate.assert_awaited_once_with(1_000_000_000)
        (key,) = await redis.keys("*")
        assert 0 < await redis.ttl(key) <= 10

        simulation.offer_units = 2_000_000_000
        other = await deposit.quote_ton(redis, 2)
        assert other.exchange_rate == 0.62359
        assert other.estimated_credit == 1.219399
        simulate.assert_awaited_with(2_000_000_000)


@pytest.mark.parametrize("amount", [0, -1, 0.1, 1.0000000001])
async def test_invalid_amount_skips_provider(
    amount: float, mocker: MockerFixture
) -> None:
    mocker.patch.object(settings, "MIN_TON_DEPOSIT_AMOUNT", 0.5)
    simulate = mocker.patch.object(stonfi_client, "simulate_ton_to_usdt")
    async with FakeAsyncRedis() as redis:
        with pytest.raises(BadRequest):
            await deposit.quote_ton(redis, amount)
    simulate.assert_not_awaited()


async def test_failed_or_invalid_quote_not_cached(mocker: MockerFixture) -> None:
    invalid = get_simulation(1)
    invalid.offer_units = 1
    mocker.patch.object(
        stonfi_client,
        "simulate_ton_to_usdt",
        side_effect=[StonfiError(), invalid, get_simulation(1)],
    )
    async with FakeAsyncRedis() as redis:
        for _ in range(2):
            with pytest.raises(FragError) as error:
                await deposit.quote_ton(redis, 1)
            assert error.value.status_code == 503
        assert (await deposit.quote_ton(redis, 1)).estimated_credit == 1.191618


async def test_quote_requires_dashboard_session(mocker: MockerFixture) -> None:
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    add_exception_handlers(app)
    subject = AuthSubject(User(), {Scope.deposit, Scope.api}, None)
    simulate = mocker.patch.object(
        stonfi_client, "simulate_ton_to_usdt", return_value=get_simulation(2)
    )
    async with FakeAsyncRedis() as redis:

        @app.middleware("http")
        async def state(request, call_next):
            request.state.auth_subject = subject
            request.state.redis = redis
            return await call_next(request)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = "/v1/deposits/ton/quote"
            assert (await client.get(path, params={"amount": 1})).status_code == 401
            simulate.assert_not_awaited()
            subject.scopes = {Scope.web}
            assert (await client.get(path, params={"amount": 0})).status_code == 422
            response = await client.get(path, params={"amount": 1})
            assert response.status_code == 200
            assert response.json()["estimatedCredit"] == 1.191618
