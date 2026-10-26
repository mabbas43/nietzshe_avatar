"""Rate limiting for the endpoints that cost money downstream.

``POST /voice/session`` books a billable call, ``POST /checkout`` creates a
Paddle transaction, and ``POST /verify/request`` sends mail to an address
somebody else typed. The taster quota binds to an email address, and an address
is claimed rather than verified, so without a limit here a script can farm free
rooms simply by varying the address.

Counters live in Postgres, shared by every worker and replica. They used to
live in process memory, which meant the effective allowance was whatever was
configured multiplied by the number of workers -- and the Dockerfile ships two.

A fixed window, not a sliding one. Sliding costs a row per request and a scan
per check; fixed costs one row per caller per window and a single atomic
increment. The trade is the familiar edge: a caller can spend the whole
allowance at the end of one window and again at the start of the next, so the
real worst case over a boundary is twice the limit. For "how many billable
calls may one IP start per hour" that is a better deal than a table scan.

If the database is unreachable the request is allowed through. A rate limiter
that fails closed turns a database blip into a total outage, and these limits
exist to bound cost, not to be the security boundary -- the entry gate and the
signed tokens are.
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from db.base import get_session
from db.models import RateLimitWindow

logger = logging.getLogger(__name__)

# Chance, per allowed request, of also clearing counters for closed windows.
# Cheap amortised housekeeping: no scheduler, no separate job, and the table
# stays proportional to live callers rather than to all callers ever.
SWEEP_PROBABILITY = 0.01


def _window_start(now: datetime, window_seconds: int) -> datetime:
    """Floor ``now`` to the window it falls in.

    Computed here rather than in SQL to keep the statement portable. Two
    processes agreeing on the boundary means their clocks agree, which on one
    host is exact and across replicas is NTP-close; being a second apart at a
    boundary costs at most one request.
    """
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % window_seconds), tz=timezone.utc)


def _increment(session: Session, bucket: str, key: str, start: datetime) -> int:
    """Count this request and return the running total for the window.

    One statement, so concurrent callers serialise in the database rather than
    reading a stale count and each deciding they are under the limit.
    """
    dialect = session.bind.dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert

    statement = (
        insert(RateLimitWindow)
        .values(bucket=bucket, key=key, window_start=start, hits=1)
        .on_conflict_do_update(
            index_elements=["bucket", "key", "window_start"],
            # References the existing row, so this is a true increment.
            set_={"hits": RateLimitWindow.hits + 1},
        )
        .returning(RateLimitWindow.hits)
    )

    hits = session.scalar(statement)
    session.commit()
    return int(hits or 1)


def _sweep(session: Session, window_seconds: int) -> None:
    """Drop counters for windows that have closed. Never fatal."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds * 2)
        session.execute(
            delete(RateLimitWindow).where(RateLimitWindow.window_start < cutoff)
        )
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        logger.debug("rate limit sweep failed; harmless", exc_info=True)


def check(
    session: Session, bucket: str, key: str, *, limit: int, window_seconds: int = 3600
) -> int:
    """Record a request. Returns seconds to wait if the caller is over, else 0."""
    if limit <= 0:  # 0 disables the limit
        return 0

    now = datetime.now(timezone.utc)
    start = _window_start(now, window_seconds)

    try:
        hits = _increment(session, bucket, key, start)
    except SQLAlchemyError:
        # Fail open: see the module docstring.
        session.rollback()
        logger.error("rate limit check failed for %s on %s; allowing", key, bucket,
                     exc_info=True)
        return 0

    if hits > limit:
        closes_at = start + timedelta(seconds=window_seconds)
        return max(1, int((closes_at - now).total_seconds()))

    if random.random() < SWEEP_PROBABILITY:
        _sweep(session, window_seconds)

    return 0


def client_key(request: Request) -> str:
    """Identify the caller.

    ``X-Forwarded-For`` is only consulted when uvicorn is run with
    ``--proxy-headers``, and is only *trustworthy* when
    ``--forwarded-allow-ips`` names the proxy rather than everything. With a
    wildcard there, any client can set the header to a fresh value per request
    and get a fresh allowance -- so the deployment note in the Dockerfile
    matters as much as this function does.

    Truncated because the value is attacker-influenced and the column is
    bounded; the leftmost entry is the original client.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def limit(name: str, *, per_hour: str):
    """Build a FastAPI dependency enforcing one named limit.

    ``per_hour`` names the settings attribute holding the hourly allowance, so
    the number stays configurable rather than baked into a decorator.
    """

    def dependency(
        request: Request,
        settings: Settings = Depends(get_settings),
        session: Session = Depends(get_session),
    ) -> None:
        allowance = getattr(settings, per_hour)
        if allowance <= 0:
            return

        key = client_key(request)
        retry_after = check(session, name, key, limit=allowance, window_seconds=3600)
        if retry_after:
            logger.warning("rate limited %s on %s (%d/hour)", key, name, allowance)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "rate_limited",
                    "message": f"Too many requests. Try again in {retry_after}s.",
                },
                headers={"Retry-After": str(retry_after)},
            )

    return dependency


def reset(session: Session | None = None) -> None:
    """Drop all counters. For tests.

    Opens its own session when not given one, so a test can call it without
    caring where the database lives.
    """
    from db.base import SessionLocal

    owned = session is None
    session = session or SessionLocal()
    try:
        session.execute(delete(RateLimitWindow))
        session.commit()
    finally:
        if owned:
            session.close()


def hits_for(session: Session, bucket: str, key: str) -> int:
    """Current count for a caller in the live window. For tests and diagnostics."""
    start = _window_start(datetime.now(timezone.utc), 3600)
    return int(
        session.scalar(
            select(RateLimitWindow.hits).where(
                RateLimitWindow.bucket == bucket,
                RateLimitWindow.key == key,
                RateLimitWindow.window_start == start,
            )
        )
        or 0
    )
