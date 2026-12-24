from pydantic import BaseModel


class StonfiRouter(BaseModel):
    address: str
    major_version: int
    minor_version: int
    pton_master_address: str | None = None
    pton_wallet_address: str | None = None
    pton_version: str | None = None


class StonfiGasParams(BaseModel):
    forward_gas: int
    estimated_gas_consumption: int


class SwapSimulation(BaseModel):
    offer_address: str
    ask_address: str
    offer_jetton_wallet: str  # router's pTON wallet for GRAM offers
    ask_jetton_wallet: str  # router's ask jetton wallet
    router_address: str
    router: StonfiRouter

    offer_units: int
    ask_units: int
    min_ask_units: int
    swap_rate: float
    price_impact: float
    gas_params: StonfiGasParams
