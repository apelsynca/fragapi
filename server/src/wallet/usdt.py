from ton_core import Address
from tonutils.clients.protocol import ClientProtocol
from tonutils.contracts.jetton import (
    get_wallet_address_get_method,
    get_wallet_data_get_method,
)
from tonutils.exceptions import RunGetMethodError

from src.config import settings
from src.wallet.ton import NETWORK, create_toncenter

_usdt_jetton_wallet_address: Address | None = None


async def resolve_usdt_wallet(owner: Address) -> Address:
    """Resolve this owner's jetton wallet using the configured USDT master."""
    async with create_toncenter(NETWORK) as client:
        return await get_wallet_address_get_method(
            client=client, address=settings.USDT_MASTER_ADDRESS, owner_address=owner
        )


async def get_usdt_jetton_wallet_address() -> Address:
    """USDT jetton wallet of the FragAPI wallet (`TON_ADDRESS`), cached forever."""
    global _usdt_jetton_wallet_address

    if _usdt_jetton_wallet_address is None:
        _usdt_jetton_wallet_address = await resolve_usdt_wallet(
            Address(settings.TON_ADDRESS)
        )

    return _usdt_jetton_wallet_address


async def get_usdt_balance(
    client: ClientProtocol, jetton_wallet_address: Address
) -> int:
    """USDT balance in base units.

    A not yet deployed jetton wallet has no get-methods, which reads as 0.
    Fails closed: callers only ever compare it against a required amount.
    """
    try:
        stack = await get_wallet_data_get_method(
            client=client, address=jetton_wallet_address
        )
    except RunGetMethodError:
        return 0
    return int(stack[0]) if stack else 0
