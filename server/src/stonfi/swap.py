"""
GRAM -> jetton swap messages for STON.fi routers, mirroring `@ston-fi/sdk`
(`RouterV1.getSwapTonToJettonTxParams`, `BaseRouterV2_1.getSwapTonToJettonTxParams`).
"""

from dataclasses import dataclass

from ton_core import Address, Cell, begin_cell, to_nano
from tonutils.contracts.wallet.messages import TONTransferBuilder

from src.kit.jetton import JETTON_TRANSFER_OP
from src.stonfi.schemas import SwapSimulation

V1_SWAP_OP = 0x25938561
V2_SWAP_OP = 0x6664DE2A
PTON_V2_TON_TRANSFER_OP = 0x01F3835D
PTON_V2_TON_TRANSFER_GAS = to_nano("0.01")
V2_DEFAULT_REFERRAL_VALUE = 10  # BPS, what the SDK sends without a referral


@dataclass
class SwapMessage:
    destination: Address
    amount: int  # nanoGRAM leaving the wallet (offer + gas)
    body: Cell

    def to_builder(self) -> TONTransferBuilder:
        return TONTransferBuilder(
            destination=self.destination, amount=self.amount, body=self.body
        )


def build_ton_to_jetton_swap(
    simulation: SwapSimulation,
    wallet_address: Address,
    *,
    deadline: int,
    query_id: int = 0,
) -> SwapMessage:
    """Swap `simulation.offer_units` nanoGRAM and send the result to `wallet_address`."""
    major_version = simulation.router.major_version
    if major_version == 1:
        return _build_v1(simulation, wallet_address, query_id=query_id)
    if major_version == 2:
        return _build_v2(
            simulation, wallet_address, deadline=deadline, query_id=query_id
        )
    raise ValueError(f"Unsupported STON.fi router version {major_version}")


def _build_v1(
    simulation: SwapSimulation, wallet_address: Address, *, query_id: int
) -> SwapMessage:
    forward_gas = simulation.gas_params.forward_gas

    swap_body = (
        begin_cell()
        .store_uint(V1_SWAP_OP, 32)
        .store_address(Address(simulation.ask_jetton_wallet))
        .store_coins(simulation.min_ask_units)
        .store_address(wallet_address)
        .store_bit(0)  # no referral
        .end_cell()
    )
    # pTON v1 is a jetton wallet: it forwards the GRAM offer to the router
    body = (
        begin_cell()
        .store_uint(JETTON_TRANSFER_OP, 32)
        .store_uint(query_id, 64)
        .store_coins(simulation.offer_units)
        .store_address(Address(simulation.router_address))
        .store_address(None)
        .store_bit(0)  # no custom payload
        .store_coins(forward_gas)
        .store_maybe_ref(swap_body)
        .end_cell()
    )

    return SwapMessage(
        destination=Address(simulation.offer_jetton_wallet),
        amount=simulation.offer_units + forward_gas,
        body=body,
    )


def _build_v2(
    simulation: SwapSimulation,
    wallet_address: Address,
    *,
    deadline: int,
    query_id: int,
) -> SwapMessage:
    forward_gas = simulation.gas_params.forward_gas

    swap_body = (
        begin_cell()
        .store_uint(V2_SWAP_OP, 32)
        .store_address(Address(simulation.ask_jetton_wallet))
        .store_address(wallet_address)  # refund
        .store_address(wallet_address)  # excesses
        .store_uint(deadline, 64)
        .store_ref(
            begin_cell()
            .store_coins(simulation.min_ask_units)
            .store_address(wallet_address)  # receiver
            .store_coins(0)  # dex custom payload forward gas
            .store_maybe_ref(None)  # dex custom payload
            .store_coins(0)  # refund forward gas
            .store_maybe_ref(None)  # refund payload
            .store_uint(V2_DEFAULT_REFERRAL_VALUE, 16)
            .store_address(None)  # referral
            .end_cell()
        )
        .end_cell()
    )
    body = (
        begin_cell()
        .store_uint(PTON_V2_TON_TRANSFER_OP, 32)
        .store_uint(query_id, 64)
        .store_coins(simulation.offer_units)
        .store_address(wallet_address)  # refund
        .store_maybe_ref(swap_body)
        .end_cell()
    )

    return SwapMessage(
        destination=Address(simulation.offer_jetton_wallet),
        amount=simulation.offer_units + forward_gas + PTON_V2_TON_TRANSFER_GAS,
        body=body,
    )
