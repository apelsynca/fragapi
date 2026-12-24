"""Avoid starting the bot, wallet, API or task consumers during cutover."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


def maintenance_app() -> FastAPI:
    app = FastAPI(openapi_url=None)

    @app.middleware("http")
    async def unavailable(request: Request, call_next):
        if request.method == "GET" and request.url.path == "/healthz":
            return JSONResponse({"status": "maintenance"})
        return JSONResponse(
            {"detail": "Balance recovery maintenance"},
            status_code=503,
            headers={"Retry-After": "300", "Cache-Control": "no-store"},
        )

    return app
