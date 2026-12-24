from ton_core import Address, AddressError

from src.config import settings

_DEPOSIT_WALLET = Address(settings.TON_ADDRESS)


def is_deposit_address(address: str | None) -> bool:
    """Compare wallet identities (workchain and hash), not display formats."""
    if not address:
        return False
    try:
        return Address(address) == _DEPOSIT_WALLET
    except (AddressError, IndexError, ValueError):
        return False
