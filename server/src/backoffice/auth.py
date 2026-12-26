import hashlib
import secrets
from typing import Annotated

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from src.config import settings
from src.redis import Redis, get_redis

COOKIE = "backoffice_session"
LOGIN_TTL = 600
ADMIN_TTL = 3 * 24 * 3600
Store = Annotated[Redis, Depends(get_redis)]
_hasher = PasswordHasher()


def credential_version() -> str:
    username = settings.BACKOFFICE_USERNAME
    encoded = settings.BACKOFFICE_PASSWORD_HASH
    if not username or not username.strip() or not encoded:
        raise ValueError("Backoffice requires both username and password hash")
    try:
        if extract_parameters(encoded).type != Type.ID:
            raise ValueError
        _hasher.verify(encoded, "")
    except VerifyMismatchError:
        # Changing either credential invalidates all existing sessions.
        return hashlib.sha256(f"{username}:{encoded}".encode()).hexdigest()
    except (ValueError, VerificationError):
        raise ValueError("Expected an Argon2id backoffice password hash") from None
    raise ValueError("Empty backoffice password is not permitted")


def session_key(request: Request, token: str, *, admin: bool) -> str:
    kind = "admin" if admin else "login"
    digest = hashlib.sha256(token.encode()).hexdigest()
    return f"backoffice:{request.app.state.credential_version}:{kind}:{digest}"


async def new_session(
    request: Request, response: Response, redis: Redis, csrf: str, *, admin: bool
) -> None:
    token = secrets.token_urlsafe(32)
    ttl = ADMIN_TTL if admin else LOGIN_TTL
    await redis.set(session_key(request, token, admin=admin), csrf, ex=ttl)
    response.set_cookie(
        COOKIE,
        token,
        max_age=ttl,
        path=request.url_for("backoffice:dashboard").path,
        secure=not (settings.is_development() or settings.is_testing()),
        httponly=True,
        samesite="lax",
    )


async def session_csrf(request: Request, redis: Redis, *, admin: bool) -> str | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return await redis.get(session_key(request, token, admin=admin))


async def require_admin(request: Request, redis: Store) -> str:
    csrf = await session_csrf(request, redis, admin=True)
    if not csrf:
        raise HTTPException(
            303, headers={"Location": request.url_for("backoffice:login").path}
        )
    return csrf


def check_csrf(expected: str | None, supplied: str) -> None:
    if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
        raise HTTPException(403, "Invalid or expired form. Reload the page.")


async def check_credentials(
    request: Request, redis: Redis, username: str, password: str
) -> bool:
    ip = request.client.host if request.client else "unknown"
    for bucket, limit in ((f"ip:{ip}", 5), ("global", 30)):
        key = f"backoffice:attempts:{bucket}"
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, 60, nx=True)
            attempts, _ = await pipe.execute()
        if attempts > limit:
            raise HTTPException(429, "Too many login attempts. Try again in a minute.")
    try:
        await run_in_threadpool(
            _hasher.verify, settings.BACKOFFICE_PASSWORD_HASH, password
        )
    except VerificationError:
        return False
    return username == settings.BACKOFFICE_USERNAME
