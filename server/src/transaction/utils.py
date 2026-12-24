from ton_core import Address, to_nano

from src.config import settings
from src.exceptions import FragError, FragRequestValidationError
from src.kit.jetton import JettonTransfer, parse_jetton_transfer
from src.kit.ton_connect import TonConnectMessage, TonConnectTransaction


def validate_tc_transaction(tc_transaction: TonConnectTransaction) -> None:
    if len(tc_transaction.messages) != 1:
        raise FragRequestValidationError(
            [
                {
                    "loc": ("transaction", "messages"),
                    "msg": "only one transaction message is required",
                    "type": "value_error",
                    "input": len(tc_transaction.messages),
                }
            ]
        )

    if tc_transaction.messages[0].payload is None:
        raise FragRequestValidationError(
            [
                {
                    "loc": ("transaction", "message", "payload"),
                    "msg": "transaction message must have a payload",
                    "type": "value_error",
                    "input": tc_transaction.messages[0].payload,
                }
            ]
        )


def get_jetton_transfer(tc_msg: TonConnectMessage) -> JettonTransfer:
    """USDT purchases come as a jetton transfer from our own jetton wallet."""
    try:
        jetton_transfer = parse_jetton_transfer(tc_msg.get_payload_cell())
    except Exception:  # noqa: BLE001 - any undecodable payload is invalid
        jetton_transfer = None

    if jetton_transfer is None or jetton_transfer.amount <= 0:
        raise FragRequestValidationError(
            [
                {
                    "loc": ("transaction", "message", "payload"),
                    "msg": "transaction message payload must be a jetton transfer",
                    "type": "value_error",
                    "input": tc_msg.payload,
                }
            ]
        )

    # Both the charging API and the signing worker must approve the embedded
    # recipient. The outer message is addressed to our own jetton wallet.
    if not settings.FRAGMENT_USDT_RECIPIENTS:
        raise FragError(
            "Purchases unavailable: no approved recipients", status_code=503
        )
    if (
        not 0 < tc_msg.amount <= to_nano(settings.FRAGMENT_MAX_GAS_TON)
        or not 0 < jetton_transfer.forward_amount < tc_msg.amount
        or not any(
            jetton_transfer.destination == Address(allowed)
            for allowed in settings.FRAGMENT_USDT_RECIPIENTS
        )
        or jetton_transfer.response_address
        not in (jetton_transfer.destination, Address(settings.TON_ADDRESS))
    ):
        raise FragError("Unapproved purchase destination or gas", status_code=503)
    return jetton_transfer
