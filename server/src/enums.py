from enum import IntEnum, StrEnum


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class PremiumMonths(IntEnum):
    THREE_MONTHS = 3
    SIX_MONTHS = 6
    YEAR = 12


class RateLimitGroup(StrEnum):
    web = "web"
    default = "default"


class TelegramLogSender(StrEnum):
    logger = "logger"
    chat = "chat"


class TransactionReason(StrEnum):
    premium = "premium"
    stars = "stars"


class BulkPurchaseStatus(StrEnum):
    pending = "pending"  # waiting to resolve recipients, nothing charged
    charged = "charged"  # items debited, waiting for the wallet send
    done = "done"


class Currency(StrEnum):
    """The API and database use `ton` for GRAM, the native coin of TON."""

    ton = "ton"
    usdt = "usdt"

    @property
    def label(self) -> str:
        return "GRAM" if self is Currency.ton else self.value.upper()
