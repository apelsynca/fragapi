from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request

from src.bot.endpoints import telegram_bot_webhook
from src.bot.webhook import setup_webhook
from src.config import settings
from src.exceptions import Forbidden


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "tokens"),
    [(None, []), ("", [""]), ("foo", []), ("foo", ["bar"]), ("foo", ["foo", "bar"])],
)
async def test_bot_webhook_fails_closed(monkeypatch, configured, tokens):
    monkeypatch.setattr(settings, "BOT_WEBHOOK_SECRET_TOKEN", configured)
    request = Request(
        {
            "type": "http",
            "headers": [
                (b"x-telegram-bot-api-secret-token", t.encode()) for t in tokens
            ],
        }
    )
    with pytest.raises(Forbidden):
        await telegram_bot_webhook(request, session=MagicMock(), redis=MagicMock())


@pytest.mark.asyncio
async def test_rotate_bot_secret_even_when_url_unchanged(monkeypatch):
    monkeypatch.setattr(settings, "BASE_URL", "https://example.test")
    bot = AsyncMock()
    monkeypatch.setattr(settings, "BOT_WEBHOOK_SECRET_TOKEN", None)
    with pytest.raises(ValueError, match="BOT_WEBHOOK_SECRET_TOKEN"):
        await setup_webhook(bot)
    bot.set_webhook.assert_not_called()
    for secret in ["first", "second"]:
        monkeypatch.setattr(settings, "BOT_WEBHOOK_SECRET_TOKEN", secret)
        await setup_webhook(bot)
        assert bot.set_webhook.await_args.kwargs["secret_token"] == secret
    assert bot.set_webhook.await_count == 2
