import json
import re
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update

from src.backoffice import auth
from src.backoffice.recovery import DB, PREVIEW_TTL, Admin
from src.backoffice.views import templates
from src.balance_migration.service import balance_migration
from src.config import settings
from src.models import BalanceCredit, User

router = APIRouter(prefix="/credits")


def preview_key(request: Request, key: UUID) -> str:
    session = auth.session_key(request, request.cookies[auth.COOKIE], admin=True)
    return f"{session}:credit:{key}"


def page(request: Request, csrf: str, *, status: int = 200, **context) -> Response:
    return templates.TemplateResponse(
        request, "credits.html", {"csrf": csrf, **context}, status_code=status
    )


@router.get("")
async def credits(
    request: Request,
    session: DB,
    csrf: Admin,
    user_id: int | None = None,
    receipt: UUID | None = None,
) -> Response:
    if not await balance_migration.is_migrated(session):
        return page(request, csrf, unavailable=True)
    entry = await session.get(BalanceCredit, receipt) if receipt else None
    recent = (
        await session.scalars(
            select(BalanceCredit).order_by(BalanceCredit.created_at.desc()).limit(20)
        )
    ).all()
    return page(request, csrf, user_id=user_id, receipt=entry, recent=recent)


@router.post("/preview")
async def preview_credit(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    csrf: Annotated[str, Form()] = "",
    user_id: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    if not await balance_migration.is_migrated(session):
        return page(request, expected, status=409, unavailable=True)
    user_id, amount = user_id.strip(), amount.strip()

    def invalid(message: str) -> Response:
        return page(
            request, expected, status=400, error=message, user_id=user_id, amount=amount
        )

    if not re.fullmatch(r"[0-9]{1,19}", user_id) or not 0 < int(user_id) < 2**63:
        return invalid("Enter a valid Telegram user ID.")
    if (
        not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,6})?", amount)
        or Decimal(amount) <= 0
    ):
        return invalid("Enter a positive USDT amount with up to six decimal places.")
    value = Decimal(amount)
    # Use PostgreSQL numeric arithmetic for balances with sub-micro purchase fees.
    row = (
        await session.execute(
            select(User, User.balance + value).where(User.id == int(user_id))
        )
    ).one_or_none()
    if not row:
        return invalid("No user found with that Telegram ID.")
    user, after = row
    if not user.balance.is_finite() or user.balance < 0:
        return invalid("Reconcile this user's balance before adding funds.")
    key = uuid4()
    await redis.set(
        preview_key(request, key),
        json.dumps(
            {"user_id": user.id, "balance": str(user.balance), "amount": amount}
        ),
        ex=PREVIEW_TTL,
    )
    return page(request, expected, user=user, amount=value, after=after, key=key)


@router.post("/confirm")
async def confirm_credit(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    key: Annotated[UUID, Form()],
    csrf: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    raw = await redis.get(preview_key(request, key))
    if not raw:
        return page(
            request,
            expected,
            status=409,
            error="Preview expired. Check recent credits before trying again.",
        )
    preview = json.loads(raw)
    user_id = preview["user_id"]
    before = Decimal(preview["balance"])
    amount = Decimal(preview["amount"])
    # Serialize retries on the user row before checking the durable receipt.
    current = await session.scalar(
        select(User.balance).where(User.id == user_id).with_for_update()
    )
    if not await session.get(BalanceCredit, key):
        if current != before:
            return page(
                request,
                expected,
                status=409,
                user_id=user_id,
                error="Balance changed. Preview the credit again.",
            )
        after = await session.scalar(
            update(User)
            .where(User.id == user_id)
            .values(balance=User.balance + amount)
            .returning(User.balance)
        )
        session.add(
            BalanceCredit(
                id=key,
                user_id=user_id,
                amount=amount,
                balance_before=before,
                balance_after=after,
                credited_by=settings.BACKOFFICE_USERNAME,
            )
        )
    url = request.url_for("backoffice:credits").path
    return RedirectResponse(f"{url}?receipt={key}", status_code=303)
