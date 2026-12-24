"""Admin-only, two-step proportional restoration with session-bound previews."""

import json
import re
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from src.backoffice import auth
from src.backoffice.recovery import DB, PREVIEW_TTL, Admin, Page
from src.backoffice.stats import PAGE_SIZE
from src.backoffice.views import templates
from src.balance_migration.service import balance_migration
from src.balance_recovery.bulk import (
    check_preview,
    confirm_distribution,
    plan_distribution,
)
from src.config import settings
from src.exceptions import BadRequest
from src.models import BalanceRestoration, BalanceSnapshot, RestorationBatch, User
from src.postgres import AsyncSession

router = APIRouter(prefix="/recovery/bulk")


def preview_key(request: Request, key: UUID) -> str:
    session = auth.session_key(request, request.cookies[auth.COOKIE], admin=True)
    return f"{session}:bulk:{key}"


async def load_preview(request: Request, redis: auth.Store, key: UUID) -> dict:
    raw = await redis.get(preview_key(request, key))
    if not raw:
        raise BadRequest(
            "Preview missing or expired. Check recent batches before trying again.",
            status_code=409,
        )
    return json.loads(raw)


async def form(
    request: Request,
    session: AsyncSession,
    csrf: str,
    *,
    page: int = 1,
    error: BadRequest | None = None,
) -> Response:
    migration = await balance_migration.get(session)
    if not migration or not migration.recovery:
        raise HTTPException(404, "Recovery is not active")
    outstanding = await session.scalar(
        select(func.coalesce(func.sum(User.owed_balance), 0))
        .join(BalanceSnapshot)
        .where(BalanceSnapshot.initial_owed > 0)
    )
    history = (
        await session.scalars(
            select(RestorationBatch)
            .order_by(RestorationBatch.created_at.desc(), RestorationBatch.id.desc())
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    return templates.TemplateResponse(
        request,
        "bulk.html",
        {
            "csrf": csrf,
            "error": error,
            "outstanding": outstanding,
            "history": history[:PAGE_SIZE],
            "page": page,
            "has_next": len(history) > PAGE_SIZE,
        },
        status_code=error.status_code if error else 200,
    )


@router.get("")
async def bulk_recovery(
    request: Request, session: DB, csrf: Admin, page: Page = 1
) -> Response:
    return await form(request, session, csrf, page=page)


async def review(
    request: Request,
    session: AsyncSession,
    csrf: str,
    *,
    page: int,
    summary,
    rows,
    has_next: bool,
    **context,
) -> Response:
    names = dict(
        (
            await session.execute(
                select(User.id, User.first_name).where(
                    User.id.in_([r.user_id for r in rows])
                )
            )
        ).all()
    )
    return templates.TemplateResponse(
        request,
        "distribution.html",
        {
            "csrf": csrf,
            "summary": summary,
            "names": names,
            "rows": rows,
            "page": page,
            "has_next": has_next,
            **context,
        },
    )


@router.post("/preview")
async def preview_distribution(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    csrf: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "",
    value: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    try:
        if not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,6})?", value.strip()):
            raise BadRequest("Enter a positive number with up to six decimal places.")
        requested = Decimal(value.strip())
        plan = await plan_distribution(session, mode, requested)
    except BadRequest as error:
        return await form(request, session, expected, error=error)
    key = uuid4()
    await redis.set(
        preview_key(request, key),
        json.dumps({"mode": mode, "requested": str(requested), "digest": plan.digest}),
        ex=PREVIEW_TTL,
    )
    return await review(
        request,
        session,
        expected,
        page=1,
        summary=plan,
        rows=plan.shares[:PAGE_SIZE],
        has_next=len(plan.shares) > PAGE_SIZE,
        key=key,
        mode=mode,
        requested=requested,
    )


@router.get("/preview/{key}")
async def distribution_page(
    request: Request,
    session: DB,
    redis: auth.Store,
    csrf: Admin,
    key: UUID,
    page: Page = 1,
) -> Response:
    try:
        preview = await load_preview(request, redis, key)
        requested = Decimal(preview["requested"])
        plan = await plan_distribution(session, preview["mode"], requested)
        check_preview(plan, preview["digest"])
    except BadRequest as error:
        return await form(request, session, csrf, error=error)
    end = page * PAGE_SIZE
    return await review(
        request,
        session,
        csrf,
        page=page,
        summary=plan,
        rows=plan.shares[end - PAGE_SIZE : end],
        has_next=len(plan.shares) > end,
        key=key,
        mode=preview["mode"],
        requested=requested,
    )


@router.post("/confirm")
async def confirm_bulk(
    request: Request,
    session: DB,
    redis: auth.Store,
    expected: Admin,
    key: Annotated[UUID, Form()],
    csrf: Annotated[str, Form()] = "",
    funded: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    try:
        if funded != "yes":
            raise BadRequest("Verify sufficient reserves before confirming.")
        preview = await load_preview(request, redis, key)
        assert settings.BACKOFFICE_USERNAME
        batch = await confirm_distribution(
            session,
            key=key,
            mode=preview["mode"],
            requested=Decimal(preview["requested"]),
            digest=preview["digest"],
            restored_by=settings.BACKOFFICE_USERNAME,
        )
    except BadRequest as error:
        return await form(request, session, expected, error=error)
    return RedirectResponse(
        request.url_for("backoffice:batch_receipt", key=batch.id).path, status_code=303
    )


@router.get("/receipts/{key}")
async def batch_receipt(
    request: Request, session: DB, csrf: Admin, key: UUID, page: Page = 1
) -> Response:
    batch = await session.get(RestorationBatch, key)
    if batch is None:
        raise HTTPException(404, "Batch not found")
    entries = (
        await session.scalars(
            select(BalanceRestoration)
            .where(BalanceRestoration.batch_id == key)
            .order_by(BalanceRestoration.user_id)
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE + 1)
        )
    ).all()
    return await review(
        request,
        session,
        csrf,
        page=page,
        summary=batch,
        rows=entries[:PAGE_SIZE],
        has_next=len(entries) > PAGE_SIZE,
        receipt=batch,
        mode=batch.mode,
        requested=batch.requested,
    )
