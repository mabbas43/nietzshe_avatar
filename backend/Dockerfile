FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    # The image only has runtime deps; stop `uv run` from trying to sync dev deps.
    UV_NO_SYNC=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first so code changes don't bust the layer cache.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .

RUN useradd --create-home --uid 1000 app
USER app

ENV PORT=8000
EXPOSE 8000
# --proxy-headers: behind Render's proxy, take the client IP from X-Forwarded-For so the
# per-IP rate limit sees visitors, not the proxy. Render terminates TLS, including wss://.
# Migrations run here because Render's preDeployCommand is paid only; with one instance there is
# no race. exec makes uvicorn PID 1's process, so it gets SIGTERM and shuts down cleanly.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
