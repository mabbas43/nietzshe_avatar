"""Conversation lifecycle around the graph: create, run a turn, end. Owns all DB writes.

A turn runs inside one transaction that holds a row lock on the conversation, so two messages
sent at once for the same conversation are handled one after the other.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.agent.graph import Emit, TurnContext, run_turn
from app.agent.state import EndReason, SavedState, initial_state, saved_state
from app.db.models import Channel, Conversation, ConversationStatus, Message, MessageRole
from app.llm.client import LLMClient, TokenBudget

logger = logging.getLogger(__name__)


class ConversationNotFound(Exception):
    pass


class ConversationClosed(Exception):
    """The conversation has already ended."""


@dataclass(frozen=True)
class TurnResult:
    reply: str
    ended: bool
    end_reason: EndReason | None


async def start_conversation(
    sessions: async_sessionmaker[AsyncSession], channel: Channel, ip_hash: str | None = None
) -> uuid.UUID:
    """Create a conversation and store the greeting as its first assistant message."""
    async with sessions() as session:
        conversation = Conversation(
            channel=channel, ip_hash=ip_hash, agent_state=SavedState().model_dump()
        )
        session.add(conversation)
        await session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT,
                content=prompts.GREETING,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()
        return conversation.id


async def get_status(
    sessions: async_sessionmaker[AsyncSession], conversation_id: uuid.UUID
) -> ConversationStatus:
    async with sessions() as session:
        status = await session.scalar(
            select(Conversation.status).where(Conversation.id == conversation_id)
        )
    if status is None:
        raise ConversationNotFound(str(conversation_id))
    return status


async def _locked(session: AsyncSession, conversation_id: uuid.UUID) -> Conversation:
    conversation = await session.scalar(
        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
    )
    if conversation is None:
        raise ConversationNotFound(str(conversation_id))
    if conversation.status is not ConversationStatus.ACTIVE:
        raise ConversationClosed(str(conversation_id))
    return conversation


async def handle_message(
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    conversation_id: uuid.UUID,
    content: str,
    emit: Emit,
    should_stop: Callable[[], bool] | None = None,
) -> TurnResult:
    """Run one visitor turn. Streams reply sentences through `emit`; persists on success only."""
    async with sessions() as session, session.begin():
        conversation = await _locked(session, conversation_id)
        rows = await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.id)
        )
        history = [{"role": m.role.value, "content": m.content} for m in rows]
        user_at = datetime.now(UTC)
        state = initial_state(
            str(conversation_id),
            conversation.channel.value,
            [*history, {"role": "user", "content": content}],
            SavedState.model_validate(conversation.agent_state or {}),
        )
        budget = TokenBudget(limit=llm.max_tokens_per_conversation, used=conversation.tokens_used)

        ctx = TurnContext(llm=llm, budget=budget, emit=emit)
        if should_stop is not None:
            ctx.should_stop = should_stop
        result = await run_turn(state, ctx)

        session.add_all(
            [
                Message(
                    conversation_id=conversation_id,
                    role=MessageRole.USER,
                    content=content,
                    created_at=user_at,
                ),
                Message(
                    conversation_id=conversation_id,
                    role=MessageRole.ASSISTANT,
                    content=result["reply"],
                    created_at=datetime.now(UTC),
                ),
            ]
        )
        conversation.tokens_used = budget.used
        conversation.agent_state = saved_state(result).model_dump()
        if result["ended"]:
            conversation.status = ConversationStatus.ENDED
            conversation.ended_at = datetime.now(UTC)
            logger.info("conversation %s ended: %s", conversation_id, result["end_reason"])
    return TurnResult(result["reply"], result["ended"], result["end_reason"])


async def end_conversation(
    sessions: async_sessionmaker[AsyncSession], conversation_id: uuid.UUID
) -> ConversationStatus:
    """The visitor closed the widget. A conversation with no visitor messages has nothing to
    process, so it goes straight to `done` instead of emailing Muhammad an empty lead."""
    async with sessions() as session, session.begin():
        conversation = await session.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conversation is None:
            raise ConversationNotFound(str(conversation_id))
        if conversation.status is not ConversationStatus.ACTIVE:
            return conversation.status
        said_anything = await session.scalar(
            select(Message.id)
            .where(Message.conversation_id == conversation_id, Message.role == MessageRole.USER)
            .limit(1)
        )
        conversation.status = ConversationStatus.ENDED if said_anything else ConversationStatus.DONE
        conversation.ended_at = datetime.now(UTC)
        return conversation.status


async def set_last_reply(
    sessions: async_sessionmaker[AsyncSession], conversation_id: uuid.UUID, spoken: str
) -> None:
    """After a voice interruption, keep only what was actually spoken of the last reply.

    Nothing spoken at all removes the reply, so the transcript shows the visitor cut in.
    """
    async with sessions() as session, session.begin():
        message = await session.scalar(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role == MessageRole.ASSISTANT,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
            .with_for_update()
        )
        if message is None:
            return
        if spoken.strip():
            message.content = spoken.strip()
        else:
            await session.delete(message)
