from datetime import datetime
from typing import Annotated

from pydantic import Field

from src.enums import Currency
from src.kit.schemas import Schema
from src.models.deposits import DepositStatus
from src.ton_transaction.schemas import TonTransaction


class DepositOptions(Schema):
    min_usdt: float
    min_ton: float
    usdt_gas_ton: float


class DepositTonQuote(Schema):
    amount: float
    exchange_rate: float
    estimated_amount: float
    estimated_fee: float
    estimated_credit: float


class DepositTonRequestMessage(Schema):
    address: str
    amount: str
    payload: str


class DepositTonMemoResponse(Schema):
    address: str
    amount: float
    memo: str


class DepositUsdtRequestMessage(Schema):
    """
    TonConnect message of a USDT jetton transfer. Send it to YOUR OWN
    USDT jetton wallet address (of `jettonMasterAddress`), with `tonAmount` nanoGRAM.
    """

    jetton_master_address: str
    destination: Annotated[str, Field(description="FragAPI wallet address")]
    amount: Annotated[str, Field(description="USDT amount in base units (6 decimals)")]
    ton_amount: Annotated[str, Field(description="nanoGRAM to attach for gas")]
    payload: Annotated[str, Field(description="base64 jetton transfer body")]


class DepositUsdtMemoResponse(Schema):
    jetton_master_address: str
    address: str
    amount: float
    memo: str


class BaseDeposit(Schema):
    currency: Currency
    amount: Annotated[float, Field(description="Amount in `currency`")]
    credited_amount: Annotated[
        float | None, Field(description="USDT that was added to the balance")
    ]
    created_at: datetime
    status: DepositStatus


class Deposit(BaseDeposit):
    ton_transaction: TonTransaction | None
