import pytest
from ton_core import Address, Cell, to_nano

from src.kit.jetton import parse_jetton_transfer
from src.stonfi.schemas import SwapSimulation
from src.stonfi.swap import (
    PTON_V2_TON_TRANSFER_GAS,
    PTON_V2_TON_TRANSFER_OP,
    V1_SWAP_OP,
    V2_SWAP_OP,
    build_ton_to_jetton_swap,
)

WALLET = Address("UQDm89iCT0ax77q5r8aEeTQoxV_tabRqFaSb5popvEnlMO6e")


def get_simulation(major_version: int) -> SwapSimulation:
    # shape of a real `/v1/swap/simulate` response
    return SwapSimulation.model_validate(
        {
            "offer_address": "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c",
            "ask_address": "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs",
            "offer_jetton_wallet": "EQARULUYsmJq1RiZ-YiH-IJLcAZUVkVff-KBPwEmmaQGH6aC",
            "ask_jetton_wallet": "EQBO7JIbnU1WoNlGdgFtScJrObHXkBp-FT5mAz8UagiG9KQR",
            "router_address": "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt",
            "router": {
                "address": "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt",
                "major_version": major_version,
                "minor_version": 0,
            },
            "offer_units": "1000000000",
            "ask_units": "1247180",
            "min_ask_units": "1234708",
            "swap_rate": "1.24718",
            "price_impact": "0.000000674",
            "gas_params": {
                "forward_gas": "185000000",
                "estimated_gas_consumption": "45000000",
            },
        }
    )


def test_v1_swap_is_pton_jetton_transfer_with_swap_payload() -> None:
    simulation = get_simulation(1)

    message = build_ton_to_jetton_swap(simulation, WALLET, deadline=0)

    assert message.destination == Address(simulation.offer_jetton_wallet)
    assert message.amount == to_nano(1) + 185_000_000

    transfer = parse_jetton_transfer(message.body)
    assert transfer.amount == to_nano(1)
    assert transfer.destination == Address(simulation.router_address)
    assert transfer.forward_amount == 185_000_000

    cs = message.body.begin_parse()
    cs.skip_bits(cs.remaining_bits - 1)
    swap = cs.load_ref().begin_parse()
    assert swap.load_uint(32) == V1_SWAP_OP
    assert swap.load_address() == Address(simulation.ask_jetton_wallet)
    assert swap.load_coins() == 1234708
    assert swap.load_address() == WALLET
    assert swap.load_bit() == 0


def test_v2_swap_is_pton_ton_transfer_with_swap_payload() -> None:
    simulation = get_simulation(2)

    message = build_ton_to_jetton_swap(simulation, WALLET, deadline=1_800_000_000)

    assert message.destination == Address(simulation.offer_jetton_wallet)
    assert message.amount == to_nano(1) + 185_000_000 + PTON_V2_TON_TRANSFER_GAS

    cs = message.body.begin_parse()
    assert cs.load_uint(32) == PTON_V2_TON_TRANSFER_OP
    cs.load_uint(64)
    assert cs.load_coins() == to_nano(1)
    assert cs.load_address() == WALLET
    swap_cell: Cell | None = cs.load_maybe_ref()
    assert swap_cell is not None

    swap = swap_cell.begin_parse()
    assert swap.load_uint(32) == V2_SWAP_OP
    assert swap.load_address() == Address(simulation.ask_jetton_wallet)
    assert swap.load_address() == WALLET  # refund
    assert swap.load_address() == WALLET  # excesses
    assert swap.load_uint(64) == 1_800_000_000

    params = swap.load_ref().begin_parse()
    assert params.load_coins() == 1234708
    assert params.load_address() == WALLET  # receiver


def test_unknown_router_version_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported STON.fi router"):
        build_ton_to_jetton_swap(get_simulation(3), WALLET, deadline=0)
