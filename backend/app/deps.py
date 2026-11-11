"""FastAPI dependencies. Tests override these with fakes and the test database."""

from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db.session import SessionLocal
from app.llm.client import LLMClient
from app.pipeline.notify import EmailSender, make_sender


def get_sessions() -> async_sessionmaker[AsyncSession]:
    return SessionLocal


@lru_cache
def get_llm() -> LLMClient:
    return LLMClient(get_settings())


@lru_cache
def get_sender() -> EmailSender:
    return make_sender(get_settings())
