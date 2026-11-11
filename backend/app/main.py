import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.deps import get_llm, get_sender, get_sessions, get_stt, get_tts
from app.logging_setup import setup_logging
from app.maintenance import maintenance_loop
from app.routers import conversations, health
from app.voice import gateway

logger = logging.getLogger(__name__)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.env == "prod":
        problems = settings.production_problems()
        if problems:
            # Fail the deploy loudly instead of serving 500s on every message.
            raise RuntimeError("missing production settings: " + "; ".join(problems))
    if get_stt() is None or get_tts() is None:
        logger.warning("voice disabled: STT_API_KEY / TTS_API_KEY / TTS_VOICE_ID not all set")
    # Recovers pipelines lost to a restart and closes abandoned conversations (SPEC 17).
    task = asyncio.create_task(maintenance_loop(get_sessions(), get_llm(), get_sender()))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(json_output=settings.env == "prod")
    app = FastAPI(title="Intake Agent", lifespan=lifespan)
    # Only the site's own origins, and only what the widget uses (SPEC section 15).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Accept"],
    )
    app.include_router(health.router)
    app.include_router(conversations.router)
    app.include_router(gateway.router)
    return app


app = create_app()
