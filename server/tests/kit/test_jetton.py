import pytest
from ton_core import Address, JettonTransferBody, TextCommentBody, begin_cell

from src.kit.jetton import (
    JETTON_TRANSFER_NOTIFICATION_OP,
    cell_from_raw_body,
    from_usdt_units,
    parse_jetton_transfer,
    parse_jetton_transfer_notification,
    to_usdt_units,
)

ADDRESS = Address("UQDm89iCT0ax77q5r8aEeTQoxV_tabRqFaSb5popvEnlMO6e")


@pytest.mark.parametrize(
    ("amount", "units"),
    [(1, 1_000_000), (0.1, 100_000), (12.345678, 12_345_678), (1.0000009, 1_000_000)],
)
def test_usdt_units_round_trip(amount: float, units: int) -> None:
    assert to_usdt_units(amount) == units
    assert from_usdt_units(units) == pytest.approx(amount, abs=1e-6)


def test_parse_jetton_transfer() -> None:
    body = JettonTransferBody(
        destination=ADDRESS,
        jetton_amount=5_250_000,
        response_address=ADDRESS,
        forward_amount=1,
        forward_payload=TextCommentBody("hi").serialize(),
        query_id=7,
    ).serialize()

    transfer = parse_jetton_transfer(body)

    assert transfer.amount == 5_250_000
    assert transfer.query_id == 7
    assert transfer.destination == ADDRESS
    assert transfer.forward_amount == 1


def test_parse_jetton_transfer_rejects_other_ops() -> None:
    with pytest.raises(ValueError, match="not a jetton transfer"):
        parse_jetton_transfer(TextCommentBody("not a transfer").serialize())


def test_parse_notification_without_payload() -> None:
    body = (
        begin_cell()
        .store_uint(JETTON_TRANSFER_NOTIFICATION_OP, 32)
        .store_uint(0, 64)
        .store_coins(42)
        .store_address(ADDRESS)
        .end_cell()
    )

    notification = parse_jetton_transfer_notification(
        cell_from_raw_body(body.to_boc().hex())
    )

    assert notification.amount == 42
    assert notification.sender == ADDRESS
    assert notification.comment is None
