import base64

import pytest
from ton_core import (
    Address,
    ExternalMessage,
    JettonTransferBody,
    TextCommentBody,
    to_nano,
)

from src.config import settings
from src.kit.jetton import to_usdt_units
from src.kit.ton_connect import TonConnectMessage, TonConnectTransaction
from tests.fixtures.random_objects import get_tc_transaction

# what Fragment sends for "usdt": a jetton transfer from our USDT jetton wallet
USDT_JETTON_WALLET_ADDRESS = "UQANtyTiJuWgo5cTdrVlzpTzhYD3Heg3ssPoeAW2dM2v6nR1"
FRAGMENT_ADDRESS = "UQDm89iCT0ax77q5r8aEeTQoxV_tabRqFaSb5popvEnlMO6e"


@pytest.fixture(autouse=True)
def approved_fragment_recipient(monkeypatch):
    monkeypatch.setattr(settings, "FRAGMENT_USDT_RECIPIENTS", [FRAGMENT_ADDRESS])


@pytest.fixture
def valid_tc_transaction() -> TonConnectTransaction:
    return get_tc_transaction(messages=[get_valid_tc_msg(amount=5.25)])


def get_usdt_transfer_payload(amount: float, ref: str = "Ref#xgMMm37mV") -> str:
    body = JettonTransferBody(
        destination=Address(FRAGMENT_ADDRESS),
        jetton_amount=to_usdt_units(amount),
        response_address=Address(FRAGMENT_ADDRESS),
        forward_amount=1,
        forward_payload=TextCommentBody(f"50 Telegram Stars \n\n{ref}").serialize(),
    )
    return base64.b64encode(body.serialize().to_boc()).decode()


def get_valid_tc_msg(amount: float = 10) -> TonConnectMessage:
    """USDT purchase of `amount` USDT."""
    return TonConnectMessage(
        address=USDT_JETTON_WALLET_ADDRESS,
        amount=to_nano("0.05"),
        payload=get_usdt_transfer_payload(amount),
    )


@pytest.fixture
def valid_tc_transaction_hash(valid_tc_transaction: TonConnectTransaction) -> str:
    tc_msg = valid_tc_transaction.messages[0]
    return ExternalMessage(
        dest=Address(tc_msg.address), body=tc_msg.get_payload_cell()
    ).normalized_hash
