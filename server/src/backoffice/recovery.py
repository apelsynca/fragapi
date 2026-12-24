"""Server-rendered admin workflow for releasing previously verified USDT debt."""

import json
import re
from decimal import ROUND_DOWN, Decimal, localcontext
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from src.backoffice import auth
from src.backoffice.recovery_review import review_account
from src.backoffice.stats import PAGE_SIZE
from src.backoffice.views import templates
from src.balance_migration.service import balance_migration
from src.balance_recovery.service import restore_balance
from src.config import settings
from src.exceptions import BadRequest
from src.models import BalanceRestoration, BalanceSnapshot, User
from src.postgres import AsyncSession, get_db_session

router = APIRouter(prefix="/recovery")
Admin = Annotated[str, Depends(auth.require_admin)]
# Finish the transaction before sending a success redirect.
DB = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
UserID = Annotated[int, Path(ge=1, le=2**63 - 1)]
Page = Annotated[int, Query(ge=1, le=100_000_000)]
PREVIEW_TTL = 600


@router.get("")
async def recovery(
    request: Request,
    session: DB,
    csrf: Admin,
    q: Annotated[str, Query(max_length=64)] = "",
    status: Literal["all", "outstanding", "partial", "restored"] = "outstanding",
    page: Page = 1,
) -> Response:
    migration = await balance_migration.get(session)
    if not migration or not migration.recovery:
        return templates.TemplateResponse(request, "recovery.html", {"csrf": csrf})

    opening = BalanceSnapshot.initial_owed
    owed = User.owed_balance
    affected = (
        select(User, (opening - owed).label("restored"))
        .join(BalanceSnapshot)
        .where(opening > 0)
    )
    totals = (
        await session.execute(
            affected.with_only_columns(
                func.count().label("users"),
                func.count().filter(owed > 0).label("remaining"),
                func.coalesce(func.sum(owed), 0).label("owed"),
                func.coalesce(func.sum(opening - owed), 0).label("restored"),
            ).select_from(User)
        )
    ).one()
    total = totals.restored + totals.owed
    progress = (
        (totals.restored * 100 / total).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if total
        else Decimal(0)
    )

    q = q.strip()
    term = q.removeprefix("@")
    if term.isascii() and term.isdigit() and int(term) <= 2**63 - 1:
        affected = affected.where(User.id == int(term))
    elif q:
        affected = affected.where(User.username.icontains(term or q, autoescape=True))
    if status == "restored":
        affected = affected.where(owed == 0)
    elif status != "all":
        affected = affected.where(owed > 0)
        if status == "partial":
            affected = affected.where(owed < opening)
    rows = (
        await session.execute(
            affected.order_by(owed.desc(), User.id)
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    return templates.TemplateResponse(
        request,
        "recovery.html",
        {
            "csrf": csrf,
            "totals": totals,
            "progress": progress,
            "q": q,
            "status": status,
            "page": page,
            "rows": rows[:PAGE_SIZE],
            "has_next": len(rows) > PAGE_SIZE,
        },
    )


async def account(session: AsyncSession, user_id: int) -> User:
    user = await session.scalar(
        select(User)
        .join(BalanceSnapshot)
        .where(User.id == user_id, BalanceSnapshot.initial_owed > 0)
        .execution_options(populate_existing=True)
    )
    if not user:
        raise HTTPException(404, "No recovery account for this user")
    return user


async def account_page(
    request: Request,
    session: AsyncSession,
    csrf: str,
    user: User,
    *,
    page: int = 1,
    receipt: UUID | None = None,
    error: BadRequest | None = None,
    preview: dict | None = None,
) -> Response:
    entries = select(BalanceRestoration).where(BalanceRestoration.user_id == user.id)
    history = (
        await session.scalars(
            entries.order_by(
                BalanceRestoration.created_at.desc(), BalanceRestoration.id.desc()
            )
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    confirmed = (
        await session.scalar(entries.where(BalanceRestoration.id == receipt))
        if receipt
        else None
    )
    return templates.TemplateResponse(
        request,
        "restore.html",
        {
            "csrf": csrf,
            "user": user,
            "preview": preview,
            "error": error,
            "confirmed": confirmed,
            "history": history[:PAGE_SIZE],
            "has_next": len(history) > PAGE_SIZE,
            "page": page,
        },
        status_code=error.status_code if error else 200,
    )


@router.get("/{user_id}")
async def recovery_user(
    request: Request,
    session: DB,
    csrf: Admin,
    user_id: UserID,
    page: Page = 1,
    receipt: UUID | None = None,
) -> Response:
    return await account_page(
        request,
        session,
        csrf,
        await account(session, user_id),
        page=page,
        receipt=receipt,
    )


@router.get("/{user_id}/review")
async def recovery_review(
    request: Request,
    session: DB,
    csrf: Admin,
    user_id: UserID,
    page: Page = 1,
) -> Response:
    user = await account(session, user_id)
    return templates.TemplateResponse(
        request,
        "recovery_review.html",
        {"user": user, "csrf": csrf, **await review_account(session, user_id, page)},
    )


def preview_key(request: Request, user_id: int, key: UUID) -> str:
    session = auth.session_key(request, request.cookies[auth.COOKIE], admin=True)
    return f"{session}:restore:{user_id}:{key}"


def parse_amount(value: str, percent: str, owed: Decimal) -> Decimal:
    if percent in {"25", "50", "75", "100"}:
        amount = (owed * int(percent) / 100).quantize(
            Decimal("0.000001"), rounding=ROUND_DOWN
        )
    elif not percent and re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,6})?", value.strip()):
        amount = Decimal(value.strip())
    else:
        raise BadRequest("Enter a USDT amount with up to six decimal places.")
    if amount <= 0 or amount > owed:
        raise BadRequest(
            "Amount must be at least 0.000001 USDT and cannot exceed the outstanding balance."
        )
    return amount


@router.post("/{user_id}/preview")
async def preview_restore(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    user_id: UserID,
    csrf: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    percent: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    user = await account(session, user_id)
    try:
        if not user.balance.is_finite() or user.balance < 0:
            raise BadRequest(
                "Invalid spendable balance. Reconcile this account before restoring."
            )
        value = parse_amount(amount, percent, user.owed_balance)
    except BadRequest as error:
        return await account_page(request, session, expected, user, error=error)

    key = uuid4()
    # The browser only gets an opaque reference. Never trust a client-supplied
    # amount, operator or balance on confirmation. Keep it briefly for retries.
    await redis.set(
        preview_key(request, user_id, key),
        json.dumps(
            {
                "amount": str(value),
                "balance": str(user.balance),
                "owed": str(user.owed_balance),
            }
        ),
        ex=PREVIEW_TTL,
    )
    with localcontext() as ctx:
        # Spendable balances can carry finer purchase fees than micro-USDT.
        # Allow 18 whole digits for the credit plus a carry into the next place.
        whole = max(18, user.balance.adjusted() + 1)
        ctx.prec = whole + max(6, -int(user.balance.as_tuple().exponent)) + 1
        preview = {
            "key": key,
            "amount": value,
            "balance": user.balance + value,
            "owed": user.owed_balance - value,
        }
    return await account_page(request, session, expected, user, preview=preview)


@router.post("/{user_id}/confirm")
async def confirm_restore(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    user_id: UserID,
    key: Annotated[UUID, Form()],
    csrf: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    raw = await redis.get(preview_key(request, user_id, key))
    try:
        if not raw:
            raise BadRequest(
                "Preview missing or expired. Check the history before trying again.",
                status_code=409,
            )
        preview = json.loads(raw)
        assert settings.BACKOFFICE_USERNAME
        entry = await restore_balance(
            session,
            user_id=user_id,
            amount=Decimal(preview["amount"]),
            restored_by=settings.BACKOFFICE_USERNAME,
            idempotency_key=key,
            expected_balances=(Decimal(preview["balance"]), Decimal(preview["owed"])),
        )
    except BadRequest as error:
        return await account_page(
            request, session, expected, await account(session, user_id), error=error
        )
    url = request.url_for("backoffice:recovery_user", user_id=user_id)
    return RedirectResponse(f"{url.path}?receipt={entry.id}", status_code=303)
