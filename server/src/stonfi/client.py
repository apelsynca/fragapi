import httpx
import structlog

from src.config import settings
from src.logging import Logger
from src.stonfi.schemas import SwapSimulation

log: Logger = structlog.get_logger()

# STON.fi addresses native GRAM with the zero address
TON_ADDRESS = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"


class StonfiError(Exception):
    pass


class StonfiClient:
    def __init__(self, base_url: str = settings.STONFI_API_URL) -> None:
        self.base_url = base_url

    async def simulate_ton_to_usdt(
        self,
        offer_nano: int,
        *,
        slippage_tolerance: float = settings.STONFI_SLIPPAGE_TOLERANCE,
    ) -> SwapSimulation:
        return await self.simulate_swap(
            offer_address=TON_ADDRESS,
            ask_address=settings.USDT_MASTER_ADDRESS,
            units=offer_nano,
            slippage_tolerance=slippage_tolerance,
        )

    async def simulate_swap(
        self,
        offer_address: str,
        ask_address: str,
        units: int,
        slippage_tolerance: float,
    ) -> SwapSimulation:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=15) as client:
            try:
                response = await client.post(
                    "/v1/swap/simulate",
                    params={
                        "offer_address": offer_address,
                        "ask_address": ask_address,
                        "units": str(units),
                        "slippage_tolerance": str(slippage_tolerance),
                        "dex_v2": "true",
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("stonfi.simulate_swap.failed", error=str(exc))
                raise StonfiError("STON.fi swap simulation failed") from exc

        return SwapSimulation.model_validate(response.json())


stonfi_client = StonfiClient()
