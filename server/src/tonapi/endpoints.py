from secrets import compare_digest

import structlog
from fastapi import Depends, Request

from src.auth.middlewares import get_bearer_token
from src.config import settings
from src.exceptions import FragError, Unauthorized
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
            await tonapi_service.process_webhook_acc_tx(
                session=session, webhook_message=message
            )
        except FragError as exc:
            log.warning("TonAPI webhook internal error", error=str(exc))
        except Exception:
            log.exception("TonAPI webhook unknown error")
