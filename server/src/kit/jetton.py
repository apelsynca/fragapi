from base64 import b64decode
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from ton_core import Address, Cell, Slice

USDT_DECIMALS = 6

JETTON_TRANSFER_OP = 0x0F8A7EA5
JETTON_TRANSFER_NOTIFICATION_OP = 0x7362D09C
TEXT_COMMENT_OP = 0


def to_usdt_units(amount: float) -> int:
    """USDT -> jetton base units (rounded down)."""
    return int((Decimal(str(amount)) * 10**USDT_DECIMALS).to_integral_value(ROUND_DOWN))


def from_usdt_units(units: int) -> float:
    """Jetton base units -> USDT."""
    return float(Decimal(units) / 10**USDT_DECIMALS)


@dataclass
class JettonTransfer:
    query_id: int
    amount: int  # base units
    destination: Address | None
    response_address: Address | None
    forward_amount: int


@dataclass
class JettonTransferNotification:
    query_id: int
    amount: int  # base units
    sender: Address | None
    comment: str | None


def parse_jetton_transfer(body: Cell) -> JettonTransfer:
    cs = body.begin_parse()
    if cs.remaining_bits < 32 or cs.load_uint(32) != JETTON_TRANSFER_OP:
        raise ValueError("not a jetton transfer")

    query_id = cs.load_uint(64)
    amount = cs.load_coins() or 0
    destination = cs.load_address()
    response_address = cs.load_address()
    cs.load_maybe_ref()  # custom payload
    forward_amount = cs.load_coins() or 0

    return JettonTransfer(
        query_id=query_id,
        amount=amount,
        destination=destination,
        response_address=response_address,
        forward_amount=forward_amount,
    )


def parse_jetton_transfer_notification(body: Cell) -> JettonTransferNotification:
    cs = body.begin_parse()
    if cs.remaining_bits < 32 or cs.load_uint(32) != JETTON_TRANSFER_NOTIFICATION_OP:
        raise ValueError("not a jetton transfer notification")

    query_id = cs.load_uint(64)
    amount = cs.load_coins() or 0
    sender = cs.load_address()

    # forward_payload:(Either Cell ^Cell)
    comment = None
    if cs.remaining_bits > 0:
        payload = cs.load_ref().begin_parse() if cs.load_bit() else cs
        comment = _load_text_comment(payload)

    return JettonTransferNotification(
        query_id=query_id, amount=amount, sender=sender, comment=comment
    )


def cell_from_raw_body(raw_body: str) -> Cell:
    """Raw message body as tonapi gives it (hex BoC, base64 as a fallback)."""
    try:
        return Cell.one_from_boc(bytes.fromhex(raw_body))
    except ValueError:
        return Cell.one_from_boc(b64decode(raw_body + "=" * (-len(raw_body) % 4)))


def _load_text_comment(cs: Slice) -> str | None:
    if cs.remaining_bits < 32 or cs.load_uint(32) != TEXT_COMMENT_OP:
        return None
    return cs.load_snake_string()
