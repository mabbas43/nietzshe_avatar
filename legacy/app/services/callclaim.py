"""One live call per interview, across every worker and replica.

This used to be a ``set`` in the router's module scope. That is correct with
exactly one worker and wrong with any more: each process holds its own copy, so
one ticket opens one call per process and every one of them bills. The
Dockerfile ships two workers, so it was wrong as deployed.

The shape of the problem is unusual enough to be worth stating: the thing being
guarded lasts up to forty-five minutes, and the guard has to survive the holder
dying. A plain lock cannot -- a killed worker would hold it until someone
noticed. So the holder refreshes a heartbeat while it works, and a claim whose
heartbeat has stopped is treated as abandoned and can be taken over. A crash
costs one heartbeat interval instead of the interview.

Everything here is a single statement. There is no read-then-write anywhere, so
two workers racing for the same interview cannot both win.
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import CallClaim

logger = logging.getLogger(__name__)

# How often the holder says it is still there, and how long silence has to last
# before the claim is up for grabs. The gap between them absorbs a slow
# database or a busy event loop without dropping a live call's claim.
HEARTBEAT_SECONDS = 20
STALE_AFTER_SECONDS = 75


def _identity() -> str:
    """This process, distinctly.

    The random suffix is not decoration: pids are recycled, and a new process
    inheriting an old pid must not be able to refresh or release a claim it
    never took.
    """
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


HOLDER = _identity()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CallInProgress(Exception):
    """Another process is running this call right now."""


def acquire(session: Session, interview_id: uuid.UUID, *, holder: str = HOLDER) -> str:
    """Claim a call, or raise :class:`CallInProgress`.

    Three outcomes, and the second is the one that needs the care:

    * no row          -- insert one and win.
    * a stale row     -- take it over, but only if it is *still* stale at the
                         moment of the write. The ``WHERE`` clause carries that
                         condition, so two workers finding the same stale claim
                         cannot both take it: the second one updates no rows.
    * a live row      -- refuse.
    """
    cutoff = _now() - timedelta(seconds=STALE_AFTER_SECONDS)

    try:
        with session.begin_nested():
            session.add(
                CallClaim(
                    interview_id=interview_id,
                    holder=holder,
                    claimed_at=_now(),
                    heartbeat_at=_now(),
                )
            )
        session.commit()
        logger.info("call %s claimed by %s", interview_id, holder)
        return holder
    except IntegrityError:
        # Somebody already holds it -- or used to.
        session.rollback()

    taken = session.execute(
        update(CallClaim)
        .where(
            CallClaim.interview_id == interview_id,
            CallClaim.heartbeat_at < cutoff,
        )
        .values(holder=holder, claimed_at=_now(), heartbeat_at=_now())
    )
    session.commit()

    if taken.rowcount == 1:
        logger.warning(
            "call %s was abandoned (no heartbeat for %ds); %s took it over",
            interview_id, STALE_AFTER_SECONDS, holder,
        )
        return holder

    existing = session.scalar(
        select(CallClaim.holder).where(CallClaim.interview_id == interview_id)
    )
    raise CallInProgress(
        f"interview {interview_id} is already running on {existing or 'another process'}"
    )


def beat(session: Session, interview_id: uuid.UUID, *, holder: str = HOLDER) -> bool:
    """Say we are still here. False means we no longer hold the claim.

    Scoped to ``holder`` so a process whose claim was taken over while it was
    stalled cannot quietly reclaim it by refreshing.
    """
    refreshed = session.execute(
        update(CallClaim)
        .where(CallClaim.interview_id == interview_id, CallClaim.holder == holder)
        .values(heartbeat_at=_now())
    )
    session.commit()
    return refreshed.rowcount == 1


def release(session: Session, interview_id: uuid.UUID, *, holder: str = HOLDER) -> None:
    """Give up a claim. Safe to call when we do not hold it."""
    session.execute(
        delete(CallClaim).where(
            CallClaim.interview_id == interview_id, CallClaim.holder == holder
        )
    )
    session.commit()


def holder_of(session: Session, interview_id: uuid.UUID) -> str | None:
    """Who holds this call, if anyone. For diagnostics."""
    return session.scalar(
        select(CallClaim.holder).where(CallClaim.interview_id == interview_id)
    )
