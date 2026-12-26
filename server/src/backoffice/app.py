import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Form, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from redis.exceptions import RedisError
from starlette.middleware.base import RequestResponseEndpoint

from src.backoffice import auth, bulk, credits, recovery
from src.backoffice.stats import (
    PAGE_SIZE,
    Ranking,
    daily_activity,
    get_snapshot,
    rank_users,
)
from src.backoffice.views import ROOT, templates
from src.postgres import AsyncSession, get_db_session

protected = APIRouter(dependencies=[Depends(auth.require_admin)])
protected.include_router(bulk.router)
protected.include_router(credits.router)
protected.include_router(recovery.router)


def redirect(request: Request, route: str) -> RedirectResponse:
    return RedirectResponse(
        request.url_for(f"backoffice:{route}").path, status_code=303
    )


async def login(request: Request, redis: auth.Store) -> Response:
    if await auth.session_csrf(request, redis, admin=True):
        return redirect(request, "dashboard")
    csrf = secrets.token_urlsafe(32)
    response = templates.TemplateResponse(request, "login.html", {"csrf": csrf})
    await auth.new_session(request, response, redis, csrf, admin=False)
    return response


async def sign_in(
    request: Request,
    redis: auth.Store,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    csrf: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(await auth.session_csrf(request, redis, admin=False), csrf)
    if not await auth.check_credentials(request, redis, username, password):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"csrf": csrf, "error": "Invalid username or password."},
            status_code=401,
        )
    await redis.delete(
        auth.session_key(request, request.cookies[auth.COOKIE], admin=False)
    )
    response = redirect(request, "dashboard")
    await auth.new_session(
        request, response, redis, secrets.token_urlsafe(32), admin=True
    )
    return response


@protected.get("/")
async def dashboard(
    request: Request,
    csrf: Annotated[str, Depends(auth.require_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    days: Literal["7", "30", "90"] = "30",
    period: Ranking = "all",
    page: Annotated[int, Query(ge=1, le=100000000)] = 1,
) -> Response:
    stats = await get_snapshot(session)
    activity = await daily_activity(session, stats, int(days))
    leaders = await rank_users(session, stats, period, page)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "csrf": csrf,
            "stats": stats,
            "days": days,
            "activity": jsonable_encoder(activity),
            "period": period,
            "page": page,
            "leaders": leaders[:PAGE_SIZE],
            "has_next": len(leaders) > PAGE_SIZE,
        },
    )


@protected.post("/logout")
async def logout(
    request: Request,
    redis: auth.Store,
    expected: Annotated[str, Depends(auth.require_admin)],
    csrf: Annotated[str, Form()] = "",
) -> Response:
    auth.check_csrf(expected, csrf)
    await redis.delete(
        auth.session_key(request, request.cookies[auth.COOKIE], admin=True)
    )
    response = redirect(request, "login")
    response.delete_cookie(
        auth.COOKIE, path=request.url_for("backoffice:dashboard").path
    )
    return response


async def security_headers(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    scripts = "'self'" if request.scope.get("endpoint") is dashboard else "'none'"
    response.headers["Content-Security-Policy"] = (
        f"default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; script-src {scripts}"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


async def unavailable(request: Request, exc: Exception) -> Response:
    return PlainTextResponse("Backoffice temporarily unavailable.", status_code=503)


def create_backoffice_app() -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.credential_version = auth.credential_version()
    app.middleware("http")(security_headers)
    app.add_exception_handler(RedisError, unavailable)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    app.get("/login")(login)
    app.post("/login")(sign_in)
    app.include_router(protected)
    return app
