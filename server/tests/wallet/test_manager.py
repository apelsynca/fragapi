from unittest.mock import MagicMock

import pytest
from ton_core import Address, to_nano
from tonutils.contracts import WalletV5R1

from src.wallet.manager import WalletManager, WalletManagerError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def wallet_mock() -> MagicMock:
    return MagicMock(spec=WalletV5R1)


async def test_get_balance_refreshes_and_returns_right(wallet_mock: MagicMock) -> None:
    wallet_mock.balance = 52
    wallet_manager = WalletManager(wallet=wallet_mock)

    balance = await wallet_manager.get_balance()

    wallet_mock.refresh.assert_called_once()
    assert balance == 52


@pytest.fixture
def usdt_wallet_manager(mocker, wallet_mock: MagicMock) -> WalletManager:
    wallet_mock.balance = to_nano(1)
    manager = WalletManager(wallet=wallet_mock)
    mocker.patch.object(manager, "get_usdt_balance", return_value=10_000_000)
    return manager


async def test_usdt_transfer_wallet_when_enough(
    usdt_wallet_manager: WalletManager, usdt_jetton_wallet_address: Address
) -> None:
    wallet = await usdt_wallet_manager.get_wallet_for_usdt_transfer(
        jetton_wallet_address=usdt_jetton_wallet_address,
        ton_amount=to_nano("0.05"),
        usdt_units=10_000_000,
    )

    assert wallet is usdt_wallet_manager.wallet


@pytest.mark.parametrize(
    ("ton_amount", "usdt_units"), [(to_nano(1), 1), (to_nano("0.05"), 10_000_001)]
)
async def test_usdt_transfer_wallet_raises_when_not_enough(
    usdt_wallet_manager: WalletManager,
    usdt_jetton_wallet_address: Address,
    ton_amount: int,
    usdt_units: int,
) -> None:
    with pytest.raises(WalletManagerError):
        await usdt_wallet_manager.get_wallet_for_usdt_transfer(
            jetton_wallet_address=usdt_jetton_wallet_address,
            ton_amount=ton_amount,
            usdt_units=usdt_units,
        )


async def test_usdt_transfer_wallet_raises_for_foreign_jetton_wallet(
    usdt_wallet_manager: WalletManager,
) -> None:
    with pytest.raises(WalletManagerError):
        await usdt_wallet_manager.get_wallet_for_usdt_transfer(
            jetton_wallet_address=Address(
                "UQBKDU9Ws58AyUg32EFMliW2eTNloL6wKXcWnZu-hZMiN-Do"
            ),
            ton_amount=1,
            usdt_units=1,
        )
