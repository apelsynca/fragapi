from types import SimpleNamespace as Record

import pytest
from ton_core import Address, begin_cell

from src.config import settings
from src.stonfi.settlement import (
    JETTON_INTERNAL_TRANSFER,
    Receipt,
    read_receipt,
    validate_quote,
)
from tests.stonfi.test_swap import get_simulation


@pytest.mark.parametrize("major", [1, 2])
def test_provider_swap_terms(major):
    q = get_simulation(major)
    assert validate_quote(q, q.offer_units) == 55562
    for field, value in [
        ("offer_address", q.ask_address),
        ("ask_address", q.offer_address),
        ("offer_units", 2),
        ("router_address", q.ask_address),
        ("offer_jetton_wallet", q.ask_jetton_wallet),
        ("ask_jetton_wallet", q.offer_jetton_wallet),
        ("min_ask_units", 1),
        ("min_ask_units", q.ask_units + 1),
    ]:
        with pytest.raises(ValueError, match="Invalid STON.fi"):
            validate_quote(q.model_copy(update={field: value}), q.offer_units)
    q.gas_params.forward_gas = 500000001
    with pytest.raises(ValueError, match="Invalid STON.fi"):
        validate_quote(q, q.offer_units)


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "reverted",
        "foreign",
        "wrong_owner",
        "wrong_wallet",
        "bounced",
        "wrong_root",
        "emulated",
        "duplicate",
        "multiple_children",
        "missing",
        "failed_root",
        "aborted_root",
        "wrong_account",
        "no_output",
        "multiple_outputs",
    ],
)
def test_verify_receipt(case):
    q = get_simulation(2)
    router = Address(q.router_address)
    wallet = Address("0:" + "88" * 32)
    recipient = Record(
        address=wallet.to_str() if case != "wrong_wallet" else q.offer_address
    )
    body = (
        begin_cell()
        .store_uint(JETTON_INTERNAL_TRANSFER, 32)
        .store_uint(0, 64)
        .store_coins(1540000)
        .store_address(router if case != "wrong_owner" else wallet)
        .store_address(None)
        .store_coins(0)
        .store_bit(0)
        .end_cell()
    )
    message = Record(
        msg_type="int_msg",
        bounced=case == "bounced",
        source=Record(
            address=q.ask_jetton_wallet if case != "foreign" else q.offer_address
        ),
        destination=recipient,
        raw_body=body.to_boc().hex(),
    )
    tx = Record(
        hash="02" * 32,
        account=recipient,
        success=True,
        aborted=case == "reverted",
        in_msg=message,
    )
    child = Record(emulated=case == "emulated", transaction=tx, children=None)
    if case == "duplicate":
        child.children = [Record(emulated=False, transaction=tx, children=None)]
    root = Record(
        hash="01" * 32,
        account=Record(
            address=wallet.to_str() if case == "wrong_account" else settings.TON_ADDRESS
        ),
        success=case != "failed_root",
        aborted=case == "aborted_root",
        in_msg=None,
        out_msgs=[],
    )
    wallet_tx = Record(
        cell=Record(
            hash=bytes.fromhex(root.hash if case != "wrong_root" else "ff" * 32)
        ),
        out_msgs=[object()] * {"no_output": 0, "multiple_outputs": 2}.get(case, 1),
    )
    trace = Record(
        transaction=root,
        emulated=False,
        children=[child] * {"missing": 0, "multiple_children": 2}.get(case, 1),
    )

    def verify():
        return read_receipt(
            trace,
            wallet_tx,
            wallet,
            router,
            Address(q.ask_jetton_wallet),
        )

    if case == "ok":
        assert verify() == Receipt(tx.hash, 1540000)
    else:
        with pytest.raises((ValueError, RuntimeError)):
            verify()
