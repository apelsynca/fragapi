import pytest
import pytest_asyncio
from pytest_mock import MockerFixture
from ton_core import Address, to_nano

from src.models import BalanceMigration
from tests.fixtures.database import SaveFixture
from tests.fixtures.ton_connect import USDT_JETTON_WALLET_ADDRESS

MIGRATION_RATE = 1.25  # USDT per GRAM


@pytest.fixture(autouse=True)
def usdt_jetton_wallet_address(mocker: MockerFixture) -> Address:
    """Never resolve our USDT jetton wallet over the network in tests."""
    address = Address(USDT_JETTON_WALLET_ADDRESS)
    mocker.patch("src.wallet.usdt._usdt_jetton_wallet_address", address)
    return address


@pytest_asyncio.fixture
async def balances_migrated(save_fixture: SaveFixture) -> BalanceMigration:
    migration = BalanceMigration(
        ton_nano_swapped=to_nano(100),
        usdt_units_received=int(100 * MIGRATION_RATE * 10**6),
        rate=MIGRATION_RATE,
        swap_message_hash=None,
        users_count=0,
    )
    await save_fixture(migration)
    return migration
