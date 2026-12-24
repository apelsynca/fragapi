import structlog
from ton_core import Address, to_nano
from tonutils.contracts import WalletV5R1

from src.config import settings
from src.logging import Logger
from src.wallet.usdt import get_usdt_balance, get_usdt_jetton_wallet_address

log: Logger = structlog.get_logger()


class WalletManagerError(Exception):
    pass


class WalletManager:
    """
    Service of a global FragAPI wallet

    Since there can be multiple wallets
    """

    def __init__(self, wallet: WalletV5R1) -> None:
        self.wallet = wallet

    async def get_balance(self) -> int:
        await self.wallet.refresh()
        return self.wallet.balance

    async def get_wallet_for_amount(self, amount: int) -> WalletV5R1:
        selected_wallet = self.wallet
        await selected_wallet.refresh()

        if (
            amount <= 0
            or selected_wallet.balance - amount
            < to_nano(settings.WALLET_TON_GAS_RESERVE)
            or selected_wallet.balance <= amount
        ):
            raise WalletManagerError(
                f"There is no wallet with balance for required amount = {amount}"
            )

        return selected_wallet

    async def get_usdt_jetton_wallet_address(self) -> Address:
        return await get_usdt_jetton_wallet_address()

    async def get_usdt_balance(self) -> int:
        return await get_usdt_balance(
            client=self.wallet.client,
            jetton_wallet_address=await self.get_usdt_jetton_wallet_address(),
        )

    async def get_wallet_for_usdt_transfer(
        self, jetton_wallet_address: Address, ton_amount: int, usdt_units: int
    ) -> WalletV5R1:
        """
        Wallet that can send `usdt_units` USDT from its own jetton wallet,
        attaching `ton_amount` nano TON for gas.
        """
        selected_wallet = self.wallet

        if jetton_wallet_address != await self.get_usdt_jetton_wallet_address():
            raise WalletManagerError(
                f"{jetton_wallet_address} is not the USDT jetton wallet of the wallet"
            )

        await selected_wallet.refresh()
        if ton_amount <= 0 or usdt_units <= 0 or selected_wallet.balance <= ton_amount:
            raise WalletManagerError(
                f"There is no wallet with TON for the gas amount = {ton_amount}"
            )

        usdt_balance = await self.get_usdt_balance()
        if usdt_balance < usdt_units:
            raise WalletManagerError(
                f"There is no wallet with USDT balance for amount = {usdt_units}"
            )

        return selected_wallet

    async def get_swappable_ton(self) -> int:
        """Nano TON that can be swapped while keeping the gas reserve."""
        balance = await self.get_balance()
        return max(0, balance - to_nano(settings.WALLET_TON_GAS_RESERVE))
