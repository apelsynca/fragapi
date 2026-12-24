from decimal import Decimal

from src.bot import custom_emoji
from src.enums import Currency
from src.models import Deposit
from src.telegram_log.tasks import admin_telegram_notification_send
from src.worker import enqueue_task

NEW_DEPOSIT_NOTIFICATION_TEXT = (
    f"{custom_emoji.PLUS_ANIMATED.html} <b>New deposit</b>\n\n"
    "User: {user_field}\n"
    "Amount: <b>{amount}</b>\n"
    "Credited: <b>{credited_amount:.2f} {balance_currency}</b>\n"
    "Balance change: <b>{prev_balance:.2f} {balance_currency}</b> "
    "-> <b>{curr_balance:.2f} {balance_currency}</b>\n\n"
    "Ref-Hash: <code>{ref_hash}</code>{ton_transaction_field}"
)
NEW_DEPOSIT_TON_TRANSACTION_TEXT = (
    "\n\n<a href='https://tonscan.org/tx/{}'>Транзакция</a>"
)


def enqueue_new_deposit_admin_log_task(deposit: Deposit) -> None:
    credited_amount = deposit.credited_amount
    balance_currency = "USDT"
    if credited_amount is None and deposit.currency == Currency.ton:
        # Outstanding GRAM request completed before the balance migration.
        credited_amount = deposit.amount
        balance_currency = "GRAM"
    credited_amount = credited_amount or 0
    ton_transaction_field = (
        NEW_DEPOSIT_TON_TRANSACTION_TEXT.format(deposit.ton_transaction.hash)
        if deposit.ton_transaction
        else ""
    )

    enqueue_task(
        admin_telegram_notification_send,
        text=NEW_DEPOSIT_NOTIFICATION_TEXT.format(
            balance_currency=balance_currency,
            amount=_format_amount(deposit),
            credited_amount=credited_amount,
            user_field=deposit.user.html_telegram_link,
            ref_hash=deposit.hash,
            ton_transaction_field=ton_transaction_field,
            prev_balance=deposit.user.balance - Decimal(str(credited_amount)),
            curr_balance=deposit.user.balance,
        ),
        with_notification=True,
    )


def _format_amount(deposit: Deposit) -> str:
    if deposit.currency == Currency.ton:
        return f"{deposit.amount:.2f} {custom_emoji.GRAM.html}"
    return f"{deposit.amount:.2f} USDT"
