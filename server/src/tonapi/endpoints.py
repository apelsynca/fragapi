from secrets import compare_digest

import structlog
from fastapi import Depends, Request

from src.auth.middlewares import get_bearer_token
from src.config import settings
from src.exceptions import FragError, FragRequestValidationError, Unauthorized
from src.logging import Logger
from src.openapi import APITag
from src.postgres import AsyncSession, get_db_session
from src.routing import APIRouter
from src.tonapi.schemas import TonAPIWebhookMessage
from src.tonapi.service import tonapi as tonapi_service

router = APIRouter(prefix="/tonapi", tags=[APITag.private])

log: Logger = structlog.get_logger()


async def require_webhook_token(request: Request) -> None:
    expected = settings.TONAPI_WEBHOOK_SECRET_TOKEN
    token = get_bearer_token(request)
    if (
        not expected.strip()
        or len(request.headers.getlist("authorization")) != 1
        or not token
        or not compare_digest(token.encode(), expected.encode())
    ):
        raise Unauthorized()


@router.post("/webhook", dependencies=[Depends(require_webhook_token)])
async def tonapi_webhook(
    message: TonAPIWebhookMessage, session: AsyncSession = Depends(get_db_session)
) -> None:
    log.info(
        "Tonapi webhook message",
        event_type=message.event_type,
        account_id=message.account_id,
        lt=message.lt,
        tx_hash=message.tx_hash,
    )

    if message.event_type == "account_tx":
        try:
            # Roll back the incoming transaction as well as the balance on
            # failure. Never acknowledge temporary failures as successful.
            async with session.begin_nested():
                await tonapi_service.process_webhook_acc_tx(
                    session=session, webhook_message=message
                )
        except FragRequestValidationError:
            log.warning("TonAPI ignored invalid transaction", tx_hash=message.tx_hash)
        except FragError as exc:
            if exc.status_code >= 500:
                raise
            log.warning("TonAPI webhook ignored", error=str(exc))
