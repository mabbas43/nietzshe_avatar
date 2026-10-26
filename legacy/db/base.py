"""SQLAlchemy declarative base + engine/session factory."""

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


engine = create_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session():
    """FastAPI dependency yielding a database session."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def advisory_lock(session: Session, key: int) -> Iterator[bool]:
    """Hold a Postgres advisory lock for the duration of a block.

    The recovery sweeps run on boot in every uvicorn worker and every replica,
    and all of them want the same rows. Without a lock that means the same
    transcript through the pipeline N times, then a collision on a unique
    index. This makes a sweep exactly-once across the whole deployment.

    Non-blocking: yields ``False`` to a caller that did not get the lock, which
    should then skip -- someone else is already doing the work.
    """
    if session.bind.dialect.name != "postgresql":
        # SQLite has no advisory locks, and a single-process dev run has no
        # race to lose.
        yield True
        return

    acquired = bool(
        session.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar()
    )
    try:
        yield acquired
    finally:
        if acquired:
            session.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            session.commit()
