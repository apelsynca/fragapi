import binascii
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from src.kit.jetton import parse_jetton_transfer
from src.kit.ton_connect import TonConnect, TonConnectData, TonConnectMessage
from tests.fixtures.ton_connect import get_usdt_transfer_payload


def test_return_request_data(mocker: MockerFixture):
    ton_connect = TonConnect.from_wallet(wallet=MagicMock(), tc_domain="somedomain.com")

    mocker.patch.object(ton_connect, "get_account", return_value={"accountInfo": "abc"})
    mocker.patch.object(ton_connect, "get_device", return_value={"deviceInfo": "def"})
    mocker.patch.object(ton_connect, "get_proof", return_value={"someproof": "payload"})

    request_data = ton_connect.get_connect_data("somepayload")
    assert isinstance(request_data, TonConnectData)

    assert request_data.account == {"accountInfo": "abc"}
    assert request_data.device == {"deviceInfo": "def"}
    assert request_data.proof == {"someproof": "payload"}


@pytest.mark.parametrize("url_safe", [False, True])
@pytest.mark.parametrize("padded", [False, True])
def test_jetton_payload_encodings(url_safe: bool, padded: bool) -> None:
    payload = get_usdt_transfer_payload(0.75)
    if url_safe:
        payload = payload.replace("+", "-").replace("/", "_")
    if not padded:
        payload = payload.rstrip("=")
    message = TonConnectMessage(address="", amount=0, payload=payload)
    assert parse_jetton_transfer(message.get_payload_cell()).amount == 750_000


def test_reject_invalid_payload_characters() -> None:
    payload = get_usdt_transfer_payload(0.75)
    message = TonConnectMessage(address="", amount=0, payload="!!!!" + payload)
    with pytest.raises(binascii.Error):
        message.get_payload_cell()
