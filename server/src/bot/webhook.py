import structlog
from aiogram import Bot

from src.config import settings
from src.logging import Logger

log: Logger = structlog.get_logger()


async def setup_webhook(bot: Bot) -> None:
    if settings.BASE_URL.startswith("http://"):
        log.warning(
            "Skipping setting up webhook, since base url is http.",
            base_url=settings.BASE_URL,
        )
        return

    if not (settings.BOT_WEBHOOK_SECRET_TOKEN or "").strip():
        raise ValueError(
            "Configure BOT_WEBHOOK_SECRET_TOKEN before enabling Telegram webhooks"
        )
    # getWebhookInfo cannot tell whether the secret changed during rotation.
    webhook_url = settings.BASE_URL + settings.BOT_WEBHOOK_PATH
    allowed_updates = ["message", "callback_query", "inline_query"]
    result = await bot.set_webhook(
        url=webhook_url,
        allowed_updates=allowed_updates,
        secret_token=settings.BOT_WEBHOOK_SECRET_TOKEN,
    )
    if not result:
        raise RuntimeError("Telegram webhook update failed")
    log.info("Telegram bot webhook set", url=webhook_url, result=result)
