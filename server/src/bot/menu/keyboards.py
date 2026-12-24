from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.config import settings


def login(bot_hash: str) -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            InlineKeyboardButton(
                text="Войти",
                url=f"{settings.PANEL_URL}/bot-login?hash={bot_hash}",
            )
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def panel(*, english: bool = False) -> InlineKeyboardMarkup:
    inline_keyboard = [
        [
            InlineKeyboardButton(
                text="🌐 Dashboard" if english else "🌐 Панель",
                url=settings.generate_panel_url("/"),
                style="primary",
            )
        ],
        [
            InlineKeyboardButton(
                text="📃 Documentation" if english else "📃 Документация",
                url=settings.DOCS_URL,
            )
        ],
        [
            InlineKeyboardButton(
                text="📄 Transaction logs" if english else "📄 Логи о транзакциях",
                callback_data="logs",
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)
