import html
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, CheckConstraint, Numeric
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from src.enums import UserRole
from src.kit.database.models import TimestampedModel

if TYPE_CHECKING:
    from .telegram_logs_sources import TelegramLogsSource
    from .transactions import Transaction


class User(TimestampedModel):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "owed_balance >= 0 AND owed_balance < 'Infinity'",
            name="ck_users_owed_balance",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    first_name: Mapped[str]
    last_name: Mapped[str | None]
    username: Mapped[str | None] = mapped_column(unique=True)
    is_premium: Mapped[bool] = mapped_column(default=False)

    signup_source: Mapped[str | None] = mapped_column(index=True)
    signup_medium: Mapped[str | None]
    signup_campaign: Mapped[str | None]
    signup_referrer: Mapped[str | None]

    # Unconstrained NUMERIC retains legacy GRAM precision and sub-cent purchase fees.
    balance: Mapped[Decimal] = mapped_column(
        Numeric(), default=Decimal(0), server_default="0"
    )
    owed_balance: Mapped[Decimal] = mapped_column(
        Numeric(24, 6), default=Decimal(0), server_default="0"
    )
    role: Mapped[UserRole] = mapped_column(default=UserRole.USER)

    transactions: Mapped[list["Transaction"]] = relationship(back_populates="user")

    telegram_logs_sources: Mapped[list["TelegramLogsSource"]] = relationship(
        back_populates="user"
    )

    @validates("balance")
    def _decimal_balance(self, key: str, value: Decimal | float) -> Decimal:
        return Decimal(str(value))

    @property
    def full_name(self) -> str:
        if self.last_name:
            return f"{self.first_name} {self.last_name}"
        return self.first_name

    @property
    def html_telegram_link(self) -> str:
        return (
            f"<a href='tg://resolve?domain={self.username}'>{html.escape(self.first_name)}</a>"
            if self.username
            else f"<a href='tg://user?id={self.id}'>{html.escape(self.first_name)}</a>"
        )
