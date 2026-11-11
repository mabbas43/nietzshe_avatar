"""Background upkeep: recover lost pipeline runs and close abandoned conversations.

The post-call pipeline runs as an in-process background task (SPEC section 13), so a restart
mid-run loses it (SPEC section 17). This runs at startup and then every few minutes:

1. Re-run the pipeline for conversations stuck in `ended`/`processing` for more than
   `STUCK_AFTER`. The pipeline is idempotent and the lead email is sent at most once.
2. End conversations left `active` with no activity for `IDLE_AFTER` (a dropped voice call
   never continued, a tab killed before it could call /end), so their lead still reaches
   Muhammad. Ones where the visitor said nothing are closed as `done`.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.service import end_conversation
from app.db.models import Conversation, ConversationStatus, Message
from app.llm.client import LLMClient
from app.logging_setup import conversation_context
from app.pipeline.notify import EmailSender
from app.pipeline.run import run_pipeline

logger = logging.getLogger(__name__)

STUCK_AFTER = timedelta(minutes=5)
IDLE_AFTER = timedelta(minutes=30)
INTERVAL_SECONDS = 300


async def stuck_conversations(
    sessions: async_sessionmaker[AsyncSession], now: datetime
) -> list[uuid.UUID]:
    async with sessions() as session:
        rows = await session.scalars(
            select(Conversation.id).where(
                Conversation.status.in_([ConversationStatus.ENDED, ConversationStatus.PROCESSING]),
                Conversation.ended_at < now - STUCK_AFTER,
            )
        )
        return list(rows)


async def idle_conversations(
    sessions: async_sessionmaker[AsyncSession], now: datetime
) -> list[uuid.UUID]:
    last_message = (
        select(Message.conversation_id, func.max(Message.created_at).label("last_at"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    last_activity = func.coalesce(last_message.c.last_at, Conversation.started_at)
    async with sessions() as session:
        rows = await session.scalars(
            select(Conversation.id)
            .outerjoin(last_message, last_message.c.conversation_id == Conversation.id)
            .where(
                Conversation.status == ConversationStatus.ACTIVE,
                last_activity < now - IDLE_AFTER,
            )
        )
        return list(rows)


async def run_maintenance(
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    sender: EmailSender,
    now: datetime | None = None,
) -> tuple[int, int]:
    """One pass. Returns (idle conversations closed, stuck pipelines re-run)."""
    now = now or datetime.now(UTC)
    idle = await idle_conversations(sessions, now)
    for conversation_id in idle:
        with conversation_context(conversation_id):
            status = await end_conversation(sessions, conversation_id)
            logger.info("closed idle conversation -> %s", status.value)

    # Just-closed idle ones are `ended` with ended_at=now, so pick them up explicitly too.
    stuck = await stuck_conversations(sessions, now)
    async with sessions() as session:
        just_ended = list(
            await session.scalars(
                select(Conversation.id).where(
                    Conversation.id.in_(idle),
                    Conversation.status == ConversationStatus.ENDED,
                )
            )
        )
    to_run = list(dict.fromkeys([*stuck, *just_ended]))
    for conversation_id in to_run:
        logger.info("recovering pipeline for %s", conversation_id)
        await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)
    return len(idle), len(to_run)


async def maintenance_loop(
    sessions: async_sessionmaker[AsyncSession], llm: LLMClient, sender: EmailSender
) -> None:
    while True:
        try:
            closed, recovered = await run_maintenance(sessions, llm, sender)
            if closed or recovered:
                logger.info("maintenance: closed %d idle, re-ran %d pipelines", closed, recovered)
        except Exception:  # keep the loop alive; the next pass retries
            logger.exception("maintenance pass failed")
        await asyncio.sleep(INTERVAL_SECONDS)
