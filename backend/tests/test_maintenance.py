import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Channel, Conversation, ConversationStatus, Message, MessageRole
from app.llm.client import LLMClient
from app.maintenance import run_maintenance
from tests.fakes import FakeProvider, FakeSender, sample_prd

Sessions = async_sessionmaker[AsyncSession]
EXTRACTION = json.dumps({"name": "Sarah", "problem_summary": "Invoices.", "lead_quality": "warm"})
NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


def _llm(*responses: str) -> LLMClient:
    settings = Settings(
        llm_chat_model="groq:openai/gpt-oss-120b", llm_doc_model="groq:openai/gpt-oss-120b"
    )
    return LLMClient(settings, providers={"groq": FakeProvider(*responses)})


async def _conversation(
    sessions: Sessions,
    status: ConversationStatus,
    *,
    started: datetime,
    ended: datetime | None = None,
    visitor_said: datetime | None = None,
) -> uuid.UUID:
    async with sessions() as session:
        conversation = Conversation(
            channel=Channel.TEXT, status=status, started_at=started, ended_at=ended
        )
        session.add(conversation)
        await session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT,
                content="Hi!",
                created_at=started,
            )
        )
        if visitor_said is not None:
            session.add(
                Message(
                    conversation_id=conversation.id,
                    role=MessageRole.USER,
                    content="I'm Sarah, I need an invoice bot.",
                    created_at=visitor_said,
                )
            )
        await session.commit()
        return conversation.id


async def _status(sessions: Sessions, cid: uuid.UUID) -> ConversationStatus:
    async with sessions() as session:
        conversation = await session.get(Conversation, cid)
        assert conversation is not None
        return conversation.status


async def test_reruns_pipelines_lost_to_a_restart(sessions: Sessions) -> None:
    old = NOW - timedelta(minutes=10)
    stuck_ended = await _conversation(
        sessions, ConversationStatus.ENDED, started=old, ended=old, visitor_said=old
    )
    stuck_processing = await _conversation(
        sessions, ConversationStatus.PROCESSING, started=old, ended=old, visitor_said=old
    )
    fresh = await _conversation(
        sessions, ConversationStatus.ENDED, started=NOW, ended=NOW, visitor_said=NOW
    )
    sender = FakeSender()
    llm = _llm(EXTRACTION, sample_prd(), EXTRACTION, sample_prd())

    closed, rerun = await run_maintenance(sessions, llm, sender, now=NOW)

    assert (closed, rerun) == (0, 2)
    assert await _status(sessions, stuck_ended) is ConversationStatus.DONE
    assert await _status(sessions, stuck_processing) is ConversationStatus.DONE
    # Just ended: its own background task is presumably still running.
    assert await _status(sessions, fresh) is ConversationStatus.ENDED
    assert len(sender.sent) == 2


async def test_closes_idle_conversations_and_processes_them(sessions: Sessions) -> None:
    long_ago = NOW - timedelta(hours=2)
    idle_with_lead = await _conversation(
        sessions, ConversationStatus.ACTIVE, started=long_ago, visitor_said=long_ago
    )
    idle_empty = await _conversation(sessions, ConversationStatus.ACTIVE, started=long_ago)
    recent = await _conversation(
        sessions,
        ConversationStatus.ACTIVE,
        started=long_ago,
        visitor_said=NOW - timedelta(minutes=5),
    )
    sender = FakeSender()

    closed, rerun = await run_maintenance(sessions, _llm(EXTRACTION, sample_prd()), sender, now=NOW)

    assert (closed, rerun) == (2, 1)
    assert await _status(sessions, idle_with_lead) is ConversationStatus.DONE
    assert await _status(sessions, idle_empty) is ConversationStatus.DONE
    assert await _status(sessions, recent) is ConversationStatus.ACTIVE
    assert len(sender.sent) == 1


async def test_second_pass_does_nothing(sessions: Sessions) -> None:
    old = NOW - timedelta(minutes=10)
    await _conversation(
        sessions, ConversationStatus.ENDED, started=old, ended=old, visitor_said=old
    )
    sender = FakeSender()
    llm = _llm(EXTRACTION, sample_prd())
    await run_maintenance(sessions, llm, sender, now=NOW)
    assert await run_maintenance(sessions, llm, sender, now=NOW) == (0, 0)
    assert len(sender.sent) == 1
