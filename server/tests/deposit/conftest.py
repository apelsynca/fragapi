from secrets import token_urlsafe

import pytest
import pytest_asyncio

from src.config import settings
from src.enums import Currency
from src.models import Deposit, TonTransaction, User
from src.models.deposits import DepositStatus
from tests.fixtures.database import SaveFixture
from tests.fixtures.random_objects import rstr
from tests.stonfi.test_swap import get_simulation


@pytest_asyncio.fixture
async def deposit(save_fixture: SaveFixture, user: User) -> Deposit:
    return await create_deposit(save_fixture, user, amount=3.252, hash=rstr("phash"))


async def create_deposit(
    save_fixture: SaveFixture,
    user: User,
    amount: float,
    hash: str | None = None,
    completed: bool = False,
    ton_transaction: TonTransaction | None = None,
    currency: Currency = Currency.ton,
) -> Deposit:
    deposit = Deposit(
        user=user,
        currency=currency,
        amount=amount,
        credited_amount=amount if completed else None,
        hash=hash if hash is not None else token_urlsafe(32),
        status=DepositStatus.completed if completed else DepositStatus.pending,
        ton_transaction=ton_transaction,
    )
    await save_fixture(deposit)
    return deposit


@pytest.fixture(autouse=True)
def approved_route(monkeypatch):
    q = get_simulation(1)
    monkeypatch.setattr(
        settings,
        "STONFI_ROUTES",
        [(1, q.router_address, q.offer_jetton_wallet, q.ask_jetton_wallet)],
    )
