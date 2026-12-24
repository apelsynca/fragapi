"""Only a successful transfer into our USDT wallet can fund a GRAM credit."""

from dataclasses import dataclass
from decimal import Decimal

from pytonapi.rest import TonapiRestClient
from pytonapi.rest.models import Trace
from ton_core import Address, Transaction, to_nano

from src.config import settings
from src.kit.jetton import cell_from_raw_body
from src.stonfi.client import TON_ADDRESS
from src.stonfi.schemas import SwapSimulation
from src.stonfi.swap import PTON_V2_TON_TRANSFER_GAS
from src.wallet.lookup import find_wallet_transaction
from src.wallet.usdt import get_usdt_jetton_wallet_address

JETTON_INTERNAL_TRANSFER = 0x178D4519


def validate_quote(quote: SwapSimulation, offer: int) -> int:
    """Check the terms of the STON.fi-selected route and return the fee in micro-USDT."""
    version = quote.router.major_version
    router = Address(quote.router_address)
    gas = quote.gas_params
    overhead = gas.forward_gas + (PTON_V2_TON_TRANSFER_GAS if version == 2 else 0)
    minimum = quote.min_ask_units
    if not (
        version in (1, 2)
        and Address(quote.offer_address) == Address(TON_ADDRESS)
        and Address(quote.ask_address) == Address(settings.USDT_MASTER_ADDRESS)
        and router == Address(quote.router.address)
        and quote.offer_units == offer > 0
        and 0 < minimum <= quote.ask_units < 2**63
        and minimum
        >= int(quote.ask_units * (1 - Decimal(str(settings.STONFI_SLIPPAGE_TOLERANCE))))
        and 0 < gas.forward_gas <= overhead <= to_nano(settings.STONFI_MAX_GAS_TON)
        and 0 < gas.estimated_gas_consumption <= overhead
        and Address(quote.offer_jetton_wallet) != Address(quote.ask_jetton_wallet)
    ):
        raise ValueError("Invalid STON.fi swap terms")
    fee = (gas.estimated_gas_consumption * minimum + offer - 1) // offer
    if fee >= minimum:
        raise ValueError("Swap fee would consume the deposit")
    return fee


@dataclass(frozen=True)
class Receipt:
    tx_hash: str
    units: int


def read_receipt(
    trace: Trace,
    wallet_tx: Transaction,
    wallet: Address,
    router: Address,
    sender: Address,
) -> Receipt:
    root = trace.transaction
    # TonAPI traces can omit out_msgs even when the child transfer is present.
    if len(wallet_tx.out_msgs) != 1:
        raise ValueError("Expected exactly one outgoing swap message")
    if (
        root.hash.lower() != wallet_tx.cell.hash.hex()
        or Address(root.account.address) != Address(settings.TON_ADDRESS)
        or not root.success
        or root.aborted
        or len(trace.children or []) != 1
    ):
        raise ValueError("Invalid swap root transaction")
    # Use raw internal_transfer messages, not TonAPI's display actions or a
    # wallet balance delta (which could include unrelated user deposits).
    pending = [trace]
    receipts = []
    while pending:
        node = pending.pop()
        if node.emulated:
            raise ValueError("Emulated swap trace")
        pending.extend(node.children or [])
        tx = node.transaction
        msg = tx.in_msg
        if (
            not tx.success
            or tx.aborted
            or Address(tx.account.address) != wallet
            or not msg
            or msg.msg_type != "int_msg"
            or msg.bounced
            or not msg.raw_body
            or not msg.source
            or Address(msg.source.address) != sender
            or not msg.destination
            or Address(msg.destination.address) != wallet
        ):
            continue
        body = cell_from_raw_body(msg.raw_body).begin_parse()
        if body.load_uint(32) != JETTON_INTERNAL_TRANSFER:
            continue
        body.load_uint(64)  # query id
        units = body.load_coins()
        if body.load_address() == router and units and units > 0:
            receipts.append(Receipt(tx.hash.lower(), units))
    if len(receipts) != 1:
        raise RuntimeError(
            "Expected one settled USDT transfer; reconcile without resending"
        )
    return receipts[0]


async def get_swap_receipt(
    message_hash: str, since: float, router: str, sender: str
) -> Receipt:
    wallet_tx = await find_wallet_transaction(message_hash, since)
    if wallet_tx is None:
        raise RuntimeError("Waiting for swap transaction; do not resend")
    async with TonapiRestClient(api_key=settings.TONAPI_API_KEY) as client:
        trace = await client.traces.get_trace(trace_id=wallet_tx.cell.hash.hex())
    return read_receipt(
        trace,
        wallet_tx,
        await get_usdt_jetton_wallet_address(),
        Address(router),
        Address(sender),
    )
