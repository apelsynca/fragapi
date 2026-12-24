import os
from datetime import timedelta
from enum import StrEnum
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from src.enums import TelegramLogSender


class Environment(StrEnum):
    development = "development"
    production = "production"
    sandbox = "sandbox"
    testing = "testing"


env = Environment(os.getenv("FRAG_ENV", Environment.development))
if env == Environment.testing:
    env_file = ".env.testing"
else:
    env_file = ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="frag_",
        env_file_encoding="utf-8",
        case_sensitive=False,
        env_file=env_file,
        extra="allow",
    )

    ENV: Environment = Environment.development
    LOG_LEVEL: str = "DEBUG"

    BASE_URL: str = "http://127.0.0.1:8000"
    PANEL_URL: str = "http://127.0.0.1:3000"
    DOCS_URL: str = "https://docs.fragapi.com"

    # Setting the rate runs recovery on deployment. Remove it to resume.
    RECOVERY_RATE: str | None = None

    @property
    def recovery_maintenance(self) -> bool:
        return self.RECOVERY_RATE is not None

    TON_ADDRESS: str = ""
    TONCENTER_API_KEY: str = Field(default="", repr=False)
    TONAPI_API_KEY: str = Field(default="", repr=False)
    TONAPI_WEBHOOK_SECRET_TOKEN: str = Field(default="", repr=False)

    WALLET_MNEMONIC: list[str] = Field(default_factory=list, repr=False)
    WALLET_SEND_INTERVAL_SECONDS: float = Field(ge=0, default=10)

    BACKOFFICE_USERNAME: str | None = None
    BACKOFFICE_PASSWORD_HASH: str | None = Field(default=None, repr=False)

    USDT_MASTER_ADDRESS: str = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
    FRAGMENT_MAX_GAS_TON: float = Field(gt=0, le=1, default=0.25)
    # GRAM that always stays on the wallet to pay gas for USDT transfers / swaps
    WALLET_TON_GAS_RESERVE: float = Field(ge=0, default=3)

    # STON.fi (GRAM -> USDT swaps)
    STONFI_MAX_GAS_TON: float = Field(gt=0, le=1, default=0.5)
    STONFI_API_URL: str = "https://api.ston.fi"
    STONFI_SLIPPAGE_TOLERANCE: float = Field(gt=0, lt=1, default=0.01)

    # User session
    USER_SESSION_TTL: timedelta = timedelta(days=7)
    BOT_LOGIN_SESSION_TTL: timedelta = timedelta(minutes=15)

    # Database
    POSTGRES_USER: str = "frag"
    POSTGRES_PWD: str = Field(default="frag", repr=False)
    POSTGRES_DATABASE: str = "frag_dev"
    POSTGRES_HOST: str = "127.0.0.1"
    POSTGRES_PORT: int = 5432
    DATABASE_POOL_SIZE: int = 5
    DATABASE_POOL_RECYCLE_SECONDS: int = 600  # 10 minutes
    DATABASE_COMMAND_TIMEOUT_SECONDS: float = 30.0

    # Telegram Bot
    BOT_TOKEN: str = Field(default="", repr=False)
    BOT_USERNAME: str = Field(default="frag_api_bot", pattern=r"^[A-Za-z0-9_]+$")
    SIGNUP_CAMPAIGNS: dict[str, dict[str, str]] = Field(default_factory=dict)
    BOT_WEBHOOK_PATH: str = "/bot/webhook"
    BOT_WEBHOOK_SECRET_TOKEN: str | None = Field(default=None, repr=False)
    TELEGRAM_LOG_SENDER: TelegramLogSender = (
        TelegramLogSender.logger
    )  # used for admin log sender aswell
    ADMIN_TELEGRAM_NOTIFICATIONS_CHAT_ID: int | str = ""
    ADMIN_TELEGRAM_LOGS_CHAT_ID: int | str = ""

    # LogTide
    LOGTIDE_TOKEN: str | None = Field(default=None, repr=False)

    REDIS_HOST: str = "127.0.0.1"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0

    AMQP_HOST: str = "127.0.0.1"
    AMQP_USER: str = "guest"
    AMQP_PWD: str = Field(default="guest", repr=False)
    AMQP_PORT: int = 5672

    # Application behaviours
    API_PRICE_MARKUP: float = Field(gt=0, default=0.01)
    API_PAGINATION_MAX_LIMIT: int = 100
    MIN_TON_DEPOSIT_AMOUNT: float = Field(gt=0, default=0.5)
    MIN_USDT_DEPOSIT_AMOUNT: float = Field(gt=0, default=1)
    MIN_NON_SILENT_AMOUNT: float = 5
    RECIPIENT_CACHE_TIME: timedelta = timedelta(minutes=10)

    FRAGMENT_SESSION_PATH: str = ""

    TELEGRAM_CHANNEL_URL: str = "https://t.me/frag_api"
    TELEGRAM_CHAT_URL: str = "https://t.me/fragapichat"

    def generate_panel_url(self, path: str) -> str:
        return f"{self.PANEL_URL}{path}"

    @property
    def redis_url(self) -> str:
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"

    @property
    def amqp_url(self) -> str:
        return f"amqp://{self.AMQP_USER}:{self.AMQP_PWD}@{self.AMQP_HOST}:{self.AMQP_PORT}/"

    def get_postgres_dsn(self, driver: Literal["asyncpg", "psycopg2"]) -> str:
        # Pass raw credentials to SQLAlchemy; '%' and other URL characters
        # in generated passwords must round-trip literally through Alembic.
        return URL.create(
            f"postgresql+{driver}",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PWD,
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DATABASE,
        ).render_as_string(hide_password=False)

    def is_development(self) -> bool:
        return self.is_environment({Environment.development})

    def is_production(self) -> bool:
        return self.is_environment({Environment.production})

    def is_sandbox(self) -> bool:
        return self.is_environment({Environment.sandbox})

    def is_testing(self) -> bool:
        return self.is_environment({Environment.testing})

    def is_environment(self, environments: set[Environment]) -> bool:
        return self.ENV in environments


settings = Settings()
