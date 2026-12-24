from decimal import Decimal
from pathlib import Path

from fastapi.templating import Jinja2Templates

ROOT = Path(__file__).parent
templates = Jinja2Templates(directory=ROOT / "templates")


def usdt(amount: Decimal) -> str:
    """Show micro-USDT and any smaller purchase fractions without rounding."""
    whole, _, fraction = format(amount, ",f").partition(".")
    return f"{whole}.{fraction.rstrip('0').ljust(2, '0')}"


templates.env.filters["usdt"] = usdt
