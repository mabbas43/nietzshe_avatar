"""Liveness and readiness.

``/health`` answers "is this process up" and must not touch anything external,
so a database blip cannot make the platform kill a healthy container.
``/ready`` answers "can this process serve traffic", which does depend on
Postgres, and is the one to point a load balancer at.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.config import get_settings
from db.base import engine

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness. No external calls."""
    settings = get_settings()
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
    }


@router.get("/ready")
def ready(response: Response) -> dict[str, object]:
    """Readiness: can this process reach the database?

    Returns 503 when it cannot, so a rolling deploy does not send traffic to a
    replica that would only produce 500s.
    """
    settings = get_settings()
    checks: dict[str, object] = {"database": "ok"}
    ok = True

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("readiness: database unreachable: %s", exc)
        checks["database"] = f"unreachable: {type(exc).__name__}"
        ok = False

    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if ok else "not_ready",
        "app": settings.app_name,
        "environment": settings.environment,
        "checks": checks,
    }
