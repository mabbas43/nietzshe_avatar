import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Channel, Conversation, ConversationStatus, Lead, Message, MessageRole
from app.llm.client import LLMClient
from app.pipeline.run import run_pipeline
from tests.fakes import FakeProvider, FakeSender, sample_prd

EXTRACTION = (
    '{"name": "Sarah Chen", "problem_summary": "Automate invoices.", "lead_quality": "warm"}'
)

Sessions = async_sessionmaker[AsyncSession]


def _llm(*responses: str) -> tuple[LLMClient, FakeProvider]:
    provider = FakeProvider(*responses)
    settings = Settings(
        llm_chat_model="groq:openai/gpt-oss-120b", llm_doc_model="groq:openai/gpt-oss-120b"
    )
    return LLMClient(settings, providers={"groq": provider}), provider


async def _conversation(
    sessions: Sessions, status: ConversationStatus = ConversationStatus.ENDED
) -> uuid.UUID:
    async with sessions() as session:
        conversation = Conversation(channel=Channel.TEXT, status=status)
        session.add(conversation)
        await session.flush()
        session.add_all(
            [
                Message(conversation_id=conversation.id, role=MessageRole.ASSISTANT, content="Hi!"),
                Message(
                    conversation_id=conversation.id, role=MessageRole.USER, content="I'm Sarah."
                ),
            ]
        )
        await session.commit()
        return conversation.id


async def _state(
    sessions: Sessions, conversation_id: uuid.UUID
) -> tuple[ConversationStatus, Lead | None]:
    async with sessions() as session:
        status = await session.scalar(
            select(Conversation.status).where(Conversation.id == conversation_id)
        )
        lead = await session.scalar(select(Lead).where(Lead.conversation_id == conversation_id))
        assert status is not None
        return status, lead


async def test_happy_path_saves_lead_emails_once_and_marks_done(sessions: Sessions) -> None:
    conversation_id = await _conversation(sessions)
    llm, _ = _llm(EXTRACTION, sample_prd())
    sender = FakeSender()

    result = await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)

    status, lead = await _state(sessions, conversation_id)
    assert result.status is ConversationStatus.DONE and result.ran
    assert status is ConversationStatus.DONE
    assert lead is not None and lead.requirements["name"] == "Sarah Chen"
    assert lead.email_sent_at is not None
    assert [a.filename for a in sender.sent[0].attachments] == [
        "prd-sarah-chen.md",
        "transcript-sarah-chen.md",
    ]
    assert "Client: I'm Sarah." in sender.sent[0].attachments[1].content


async def test_rerun_of_a_done_conversation_does_nothing(sessions: Sessions) -> None:
    conversation_id = await _conversation(sessions)
    sender = FakeSender()
    llm, _ = _llm(EXTRACTION, sample_prd())
    await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)

    llm_again, provider_again = _llm()
    result = await run_pipeline(conversation_id, sessions=sessions, llm=llm_again, sender=sender)

    assert not result.ran
    assert len(sender.sent) == 1
    assert provider_again.calls == []


async def test_llm_failure_marks_failed_and_still_emails_transcript(sessions: Sessions) -> None:
    conversation_id = await _conversation(sessions)
    llm, _ = _llm('{"email": "bad"}', '{"email": "still bad"}')  # extraction fails twice
    sender = FakeSender()

    result = await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)

    status, lead = await _state(sessions, conversation_id)
    assert result.status is ConversationStatus.FAILED and result.error
    assert status is ConversationStatus.FAILED
    assert lead is None
    assert sender.sent[0].subject.startswith("[failed]")
    assert "Client: I'm Sarah." in sender.sent[0].attachments[0].content


async def test_rerun_after_email_failure_reuses_the_saved_lead(sessions: Sessions) -> None:
    conversation_id = await _conversation(sessions)
    llm, _ = _llm(EXTRACTION, sample_prd())
    # Lead email fails, then the failure email fails too.
    await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=FakeSender(fail_times=2))
    status, lead = await _state(sessions, conversation_id)
    assert status is ConversationStatus.FAILED
    assert lead is not None and lead.email_sent_at is None

    llm_again, provider_again = _llm()
    sender = FakeSender()
    result = await run_pipeline(conversation_id, sessions=sessions, llm=llm_again, sender=sender)

    assert result.status is ConversationStatus.DONE
    assert provider_again.calls == []  # no regeneration
    assert len(sender.sent) == 1 and sender.sent[0].subject.startswith("[warm]")


async def test_active_conversation_is_not_processed(sessions: Sessions) -> None:
    conversation_id = await _conversation(sessions, ConversationStatus.ACTIVE)
    llm, provider = _llm()

    result = await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=FakeSender())

    assert not result.ran and result.status is ConversationStatus.ACTIVE
    assert provider.calls == []


async def test_unknown_conversation_raises(sessions: Sessions) -> None:
    llm, _ = _llm()

    with pytest.raises(LookupError):
        await run_pipeline(uuid.uuid4(), sessions=sessions, llm=llm, sender=FakeSender())
