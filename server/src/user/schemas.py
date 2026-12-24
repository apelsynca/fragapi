from typing import Annotated

from pydantic import Field

from src.enums import Currency
from src.kit.schemas import Schema


class BaseUser(Schema):
    id: Annotated[int, Field(description="The Telegram ID of the user.")]
    first_name: str
    last_name: str | None
    username: str | None


class UserRead(BaseUser):
    balance: Annotated[float, Field(description="Balance in balanceCurrency")]
    balance_currency: Currency
    owed_balance: Annotated[
        float,
        Field(
            description="Outstanding USDT automatically applied to service fees only"
        ),
    ]
