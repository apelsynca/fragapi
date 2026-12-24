FROM python:3.13-slim-bookworm 

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /uvx /bin/

ADD . /app

WORKDIR /app

RUN uv sync --locked

# Compose runs pre_deploy on every boot. For standalone images, preserve the
# existing startup unless recovery was explicitly requested in the environment.
CMD ["sh", "-ec", "if [ -n \"${FRAG_RECOVERY_RATE+x}${FRAG_RECOVERY_CONFIRM+x}\" ]; then uv run task pre_deploy; fi; exec uv run uvicorn src.app:app --host 0.0.0.0 --port 8000"]
