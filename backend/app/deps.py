"""FastAPI dependencies. Tests override these with fakes and the test database."""

from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db.session import SessionLocal
from app.llm.client import LLMClient
from app.pipeline.notify import EmailSender, make_sender
from app.voice.stt import STTError, STTProvider, build_stt
from app.voice.tts import TTSError, TTSProvider, build_tts


def get_sessions() -> async_sessionmaker[AsyncSession]:
    return SessionLocal


@lru_cache
def get_llm() -> LLMClient:
    return LLMClient(get_settings())


@lru_cache
def get_sender() -> EmailSender:
    return make_sender(get_settings())


@lru_cache
def get_stt() -> STTProvider | None:
    """None when voice isn't configured; the gateway then tells the client voice is off."""
    try:
        return build_stt(get_settings())
    except STTError:
        return None


@lru_cache
def get_tts() -> TTSProvider | None:
    try:
        return build_tts(get_settings())
    except TTSError:
        return None
