"""FastAPI entrypoint: webhooks + API."""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.config_check import enforce
from app.logging_config import configure_logging
from app.routers import checkout, health, operator, verify, voice

settings = get_settings()
configure_logging(settings.log_level)

logger = logging.getLogger(__name__)


def _recover_stalled_interviews() -> None:
    """Re-run whatever the last process dropped. Runs off the startup path.

    Four sweeps, in the order the pipeline writes them. First the proposals:
    an interview whose pipeline run never finished. Then the packs: an
    interview that got its proposal but not its ten documents, which is the
    likelier loss, because the pack is written last and in a daemon thread that
    a redeploy kills without ceremony. Then the deliveries: a pack that was
    written but never mailed, which is the same daemon thread a second later.
    Last, the client notes: a lead who was interviewed and then heard nothing.

    The order is what makes the third one work -- a pack repaired by the second
    sweep is whole by the time the third looks for something to send.

    The note sweep comes last but has the widest window of the four: the note
    is drafted at the end of the pipeline and sent after the proposal is
    stored, so anything interrupting the run between those two points leaves a
    lead waiting on a reply that was written and never sent.

    Each of these is a full pipeline run against a real model, so a backlog
    would otherwise hold the server in startup for minutes and trip the
    container healthcheck. Sequential on purpose once running: recovery should
    not stampede the model API.
    """
    # Imported here so a misconfigured database cannot stop the module
    # importing -- the readiness probe is what should report that.
    from app.services.client_note import recover_notes
    from app.services.delivery import recover_deliveries
    from app.services.interviews import recover_and_process
    from app.services.packs import recover_packs

    try:
        recover_and_process(limit=settings.recover_stalled_limit)
    except Exception:
        logger.exception("startup recovery failed; continuing")

    # Separate try: a pipeline sweep that blew up must not cost the interviews
    # that only need their pack written, and the pack sweep picks up whatever
    # the pass above just produced.
    try:
        recover_packs(limit=settings.recover_packs_limit)
    except Exception:
        logger.exception("startup pack recovery failed; continuing")

    # And again: a pack that exists but was never sent is invisible to the one
    # person who needs it, so this runs even if the sweep above failed.
    try:
        recover_deliveries(limit=settings.recover_packs_limit)
    except Exception:
        logger.exception("startup pack delivery recovery failed; continuing")

    # Independent of all three above: the note is drafted by the pipeline and
    # does not wait on the pack, so a lead can be owed a reply even when every
    # sweep before this one found nothing to do.
    try:
        recover_notes(limit=settings.recover_stalled_limit)
    except Exception:
        logger.exception("startup client note recovery failed; continuing")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate configuration, then recover anything the last process dropped."""
    enforce(settings)

    if settings.recover_stalled_on_startup:
        # Daemon thread: the server starts serving immediately, and a shutdown
        # mid-recovery is safe because the sweep is re-entrant -- anything left
        # unfinished is picked up by the next boot.
        threading.Thread(
            target=_recover_stalled_interviews,
            name="recover-stalled",
            daemon=True,
        ).start()

    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    debug=settings.debug,
    lifespan=lifespan,
)

# The Next.js frontend is a separate origin (Vercel), so it needs CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(checkout.router)
app.include_router(operator.router)
app.include_router(verify.router)
app.include_router(voice.router)
