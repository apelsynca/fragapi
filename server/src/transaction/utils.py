from src.exceptions import FragRequestValidationError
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

    return jetton_transfer
