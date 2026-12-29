import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.config import Settings
from app.db.models import Conversation, ConversationStatus, Lead, Message, MessageRole
from app.deps import get_llm, get_sender, get_sessions
from app.llm.client import LLMClient, LLMError
from app.main import create_app
from tests.fakes import FakeProvider, FakeSender, sample_prd

Sessions = async_sessionmaker[AsyncSession]

EXTRACTION = json.dumps(
    {
        "name": "Sarah",
        "email": "sarah@brightlane.co",
        "problem_summary": "Automate invoices.",
        "lead_quality": "warm",
    }
)


class Harness:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions
        self.provider = FakeProvider()
        self.sender = FakeSender()
        self.app = create_app()
        llm = LLMClient(
            Settings(
                llm_chat_model="groq:openai/gpt-oss-120b", llm_doc_model="groq:openai/gpt-oss-120b"
            ),
            providers={"groq": self.provider},
        )
        self.app.dependency_overrides[get_sessions] = lambda: sessions
        self.app.dependency_overrides[get_llm] = lambda: llm
        self.app.dependency_overrides[get_sender] = lambda: self.sender

    def script(self, *responses: str) -> None:
        self.provider._responses.extend(responses)


@pytest.fixture
async def harness(sessions: Sessions) -> AsyncIterator[tuple[Harness, httpx.AsyncClient]]:
    h = Harness(sessions)
    transport = httpx.ASGITransport(app=h.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield h, client


def _events(body: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def _create(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/conversations", json={"channel": "text"})
    assert response.status_code == 201
    body = response.json()
    assert body["greeting"] == prompts.GREETING
    return str(body["conversation_id"])


async def test_create_stores_greeting_and_hashed_ip(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = uuid.UUID(await _create(client))
    async with h.sessions() as session:
        conversation = await session.get(Conversation, conversation_id)
        messages = list(await session.scalars(select(Message)))
    assert conversation is not None and conversation.status is ConversationStatus.ACTIVE
    assert conversation.ip_hash is not None and len(conversation.ip_hash) == 64
    assert [(m.role, m.content) for m in messages] == [(MessageRole.ASSISTANT, prompts.GREETING)]


async def test_message_streams_sse_and_persists_the_turn(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = await _create(client)
    h.script(json.dumps({"name": "Sarah"}), "Hi Sarah. What do you want to build?")

    response = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": "I'm Sarah"}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _events(response.text)
    assert events == [
        {"type": "token", "text": "Hi Sarah."},
        {"type": "token", "text": " What do you want to build?"},
        {"type": "done", "ended": False},
    ]
    async with h.sessions() as session:
        rows = await session.scalars(select(Message).order_by(Message.created_at))
        roles = [m.role for m in rows]
        conversation = await session.get(Conversation, uuid.UUID(conversation_id))
    assert roles == [MessageRole.ASSISTANT, MessageRole.USER, MessageRole.ASSISTANT]
    assert conversation is not None
    assert conversation.agent_state is not None
    assert conversation.agent_state["collected"] == {"name": "Sarah"}
    assert conversation.tokens_used == 30  # two calls x 15 fake tokens


async def test_ending_turn_runs_pipeline_and_emails_once(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = await _create(client)
    async with h.sessions() as session:
        conversation = await session.get(Conversation, uuid.UUID(conversation_id))
        assert conversation is not None
        conversation.agent_state = {
            "collected": {"name": "Sarah", "email": "sarah@brightlane.co"},
            "missing": [],
            "summary_given": True,
        }
        await session.commit()

    h.script(
        json.dumps({"confirmed_summary": True}),
        "Great, Muhammad will email you within 24 hours.",
        EXTRACTION,
        sample_prd(),
    )
    response = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": "Yes, correct!"}
    )
    assert _events(response.text)[-1] == {"type": "done", "ended": True}

    async with h.sessions() as session:
        conversation = await session.get(Conversation, uuid.UUID(conversation_id))
        lead = await session.scalar(select(Lead))
    assert conversation is not None and conversation.status is ConversationStatus.DONE
    assert lead is not None and lead.email_sent_at is not None
    assert len(h.sender.sent) == 1 and h.sender.sent[0].subject.startswith("[warm]")

    again = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": "hello?"}
    )
    assert again.status_code == 409


async def test_end_runs_pipeline_when_visitor_said_something(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = await _create(client)
    h.script(json.dumps({"name": "Sarah"}), "Hi Sarah. What do you need?", EXTRACTION, sample_prd())
    await client.post(f"/api/conversations/{conversation_id}/messages", json={"content": "Sarah"})

    response = await client.post(f"/api/conversations/{conversation_id}/end")
    assert response.json() == {"status": "ended"}
    async with h.sessions() as session:
        conversation = await session.get(Conversation, uuid.UUID(conversation_id))
    assert conversation is not None and conversation.status is ConversationStatus.DONE
    assert len(h.sender.sent) == 1


async def test_end_with_no_visitor_messages_skips_the_pipeline(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = await _create(client)
    response = await client.post(f"/api/conversations/{conversation_id}/end")
    assert response.json() == {"status": "done"}
    assert h.sender.sent == []


async def test_llm_failure_sends_error_event_and_keeps_conversation_open(
    harness: tuple[Harness, httpx.AsyncClient],
) -> None:
    h, client = harness
    conversation_id = await _create(client)

    async def broken(**_: Any) -> Any:
        raise LLMError("down")

    h.provider.complete = broken  # type: ignore[method-assign]
    response = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": "Hi"}
    )
    events = _events(response.text)
    assert events[0]["type"] == "error"
    assert events[-1] == {"type": "done", "ended": False}
    async with h.sessions() as session:
        count = len(list(await session.scalars(select(Message))))
    assert count == 1  # only the greeting: the failed turn was rolled back


async def test_unknown_conversation_is_404(harness: tuple[Harness, httpx.AsyncClient]) -> None:
    _, client = harness
    missing = uuid.uuid4()
    response = await client.post(f"/api/conversations/{missing}/messages", json={"content": "x"})
    assert response.status_code == 404
    assert (await client.post(f"/api/conversations/{missing}/end")).status_code == 404


async def test_empty_message_is_rejected(harness: tuple[Harness, httpx.AsyncClient]) -> None:
    _, client = harness
    conversation_id = await _create(client)
    response = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": ""}
    )
    assert response.status_code == 422
