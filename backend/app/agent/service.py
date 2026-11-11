"""Conversation lifecycle around the graph: create, run a turn, end. Owns all DB writes.

A turn runs inside one transaction that holds a row lock on the conversation, so two messages
sent at once for the same conversation are handled one after the other.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.agent.graph import Emit, TurnContext, run_turn
from app.agent.guardrails import sanitize_user_text
from app.agent.state import EndReason, SavedState, initial_state, saved_state
from app.db.models import Channel, Conversation, ConversationStatus, Message, MessageRole
from app.llm.client import LLMClient, TokenBudget
from app.logging_setup import conversation_context

logger = logging.getLogger(__name__)


class ConversationNotFound(Exception):
    pass


class ConversationClosed(Exception):
    """The conversation has already ended."""


class EmptyMessage(Exception):
    """Nothing left of the message after sanitising."""


def _cost(value: float, known: bool) -> str:
    return f"{value:.6f}" if known else f">={value:.6f} (some models unpriced)"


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


async def count_recent_conversations(
    sessions: async_sessionmaker[AsyncSession], ip_hash: str, window: timedelta
) -> int:
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Conversation)
            .where(
                Conversation.ip_hash == ip_hash,
                Conversation.started_at > datetime.now(UTC) - window,
            )
        )
    return count or 0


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
    """Run one visitor turn. Streams reply sentences through `emit`; persists on success only.

    `content` is sanitised here (HTML/markdown stripped) before it reaches the agent or the DB.
    """
    content = sanitize_user_text(content)
    if not content:
        raise EmptyMessage(str(conversation_id))
    with conversation_context(conversation_id):
        return await _handle_message(sessions, llm, conversation_id, content, emit, should_stop)


async def _handle_message(
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    conversation_id: uuid.UUID,
    content: str,
    emit: Emit,
    should_stop: Callable[[], bool] | None,
) -> TurnResult:
    async with sessions() as session, session.begin():
        conversation = await _locked(session, conversation_id)
        rows = await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.id)
        )
        history = [{"role": m.role.value, "content": m.content} for m in rows]
        user_at = datetime.now(UTC)
        before = SavedState.model_validate(conversation.agent_state or {})
        state = initial_state(
            str(conversation_id),
            conversation.channel.value,
            [*history, {"role": "user", "content": content}],
            before,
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
        after = saved_state(result)
        after.cost_usd = before.cost_usd + budget.cost_usd
        after.cost_known = before.cost_known and budget.cost_known
        conversation.tokens_used = budget.used
        conversation.agent_state = after.model_dump()
        logger.info(
            "turn %d tokens=%d total_tokens=%d turn_cost_usd=%.6f total_cost_usd=%s",
            after.turn_count,
            sum(u.total_tokens for u in budget.calls),
            budget.used,
            budget.cost_usd,
            _cost(after.cost_usd, after.cost_known),
        )
        if result["ended"]:
            conversation.status = ConversationStatus.ENDED
            conversation.ended_at = datetime.now(UTC)
            logger.info(
                "conversation ended: reason=%s turns=%d total_tokens=%d total_cost_usd=%s",
                result["end_reason"],
                after.turn_count,
                budget.used,
                _cost(after.cost_usd, after.cost_known),
            )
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
