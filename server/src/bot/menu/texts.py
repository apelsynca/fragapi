from decimal import Decimal

MENU = (
    "{emoji} Привет, <b>{full_name}</b>\n\n"
    "{balances}\n\n"
    "Подписывайтесь на <a href='{channel_url}'>наш канал</a> и вступайте в <a href='{chat_url}'>наш чат</a>."
)
MENU_EN = (
    "{emoji} Hello, <b>{full_name}</b>\n\n"
    "{balances}\n\n"
    "Follow <a href='{channel_url}'>our channel</a> and join <a href='{chat_url}'>our chat</a>."
)
AUTHORIZATION_SUCCESS = "🚪 Авторизовал.\n\nЧтобы войти кнопка снизу 👇"


def balances(balance: Decimal, owed: Decimal, *, migrated: bool, english: bool) -> str:
    if not migrated:
        label = "Balance before migration" if english else "Баланс до перехода на USDT"
        return f"{label}: <b>{balance:f} GRAM</b>"

    label = "Available" if english else "Доступно"
    amount = f"{balance:.9f}".rstrip("0").rstrip(".")
    text = f"{label}: <b>{amount} USDT</b>"
    if owed > 0:
        label = "Awaiting restoration" if english else "Ожидает восстановления"
        amount = f"{owed:.6f}".rstrip("0").rstrip(".")
        text += f"\n{label}: <b>{amount} USDT</b>"
        text += (
            "\nService fees are deducted from this amount first."
            if english
            else "\nКомиссия сервиса сначала списывается из этой суммы."
        )
    return text
