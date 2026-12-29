"""SPEC section 15 / M7: every limit is enforced and ends the conversation gracefully."""

import io
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.agent.guardrails import sanitize_user_text
from app.agent.state import MAX_MESSAGES
from app.config import Settings, get_settings
from app.db.models import Conversation, ConversationStatus, Message, MessageRole
from app.deps import get_llm, get_sender, get_sessions
from app.llm.client import PRICES_PER_MTOK, LLMClient, TokenBudget, Usage, estimate_cost
from app.logging_setup import ContextFilter, JSONFormatter, conversation_context
from app.main import create_app
from tests.fakes import FakeProvider, FakeSender, sample_prd

Sessions = async_sessionmaker[AsyncSession]
EXTRACTION = json.dumps({"name": "Sarah", "problem_summary": "Invoices.", "lead_quality": "warm"})


class Api:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions
        self.provider = FakeProvider()
        self.sender = FakeSender()
        settings = Settings(
            llm_chat_model="groq:openai/gpt-oss-120b",
            llm_doc_model="groq:openai/gpt-oss-120b",
            max_tokens_per_conversation=1000,
        )
        self.llm = LLMClient(settings, providers={"groq": self.provider})
        self.app = create_app()
        self.app.dependency_overrides[get_sessions] = lambda: sessions
        self.app.dependency_overrides[get_llm] = lambda: self.llm
        self.app.dependency_overrides[get_sender] = lambda: self.sender

    def client(self, ip: str = "203.0.113.7") -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, client=(ip, 4000))
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    async def create(self, client: httpx.AsyncClient) -> uuid.UUID:
        response = await client.post("/api/conversations", json={"channel": "text"})
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["conversation_id"])

    async def say(self, client: httpx.AsyncClient, cid: uuid.UUID, text: str) -> list[Any]:
        response = await client.post(f"/api/conversations/{cid}/messages", json={"content": text})
        assert response.status_code == 200, response.text
        return [json.loads(x[6:]) for x in response.text.splitlines() if x.startswith("data: ")]

    async def conversation(self, cid: uuid.UUID) -> Conversation:
        async with self.sessions() as session:
            conversation = await session.get(Conversation, cid)
            assert conversation is not None
            return conversation


@pytest.fixture
async def api(sessions: Sessions) -> AsyncIterator[Api]:
    yield Api(sessions)


# --- rate limit: 3 new conversations per IP hash per hour --------------------------------


async def test_fourth_conversation_from_one_ip_in_an_hour_is_refused(api: Api) -> None:
    async with api.client() as client:
        for _ in range(3):
            await api.create(client)
        refused = await client.post("/api/conversations", json={"channel": "text"})
    assert refused.status_code == 429
    assert "try again" in refused.json()["detail"]
    async with api.client(ip="198.51.100.9") as other:
        await api.create(other)


async def test_rate_limit_window_is_one_hour(api: Api) -> None:
    async with api.client() as client:
        ids = [await api.create(client) for _ in range(3)]
        async with api.sessions() as session:
            for cid in ids:
                conversation = await session.get(Conversation, cid)
                assert conversation is not None
                conversation.started_at = datetime.now(UTC) - timedelta(hours=1, minutes=1)
            await session.commit()
        await api.create(client)


async def test_ip_is_stored_only_as_a_salted_hash(api: Api) -> None:
    async with api.client(ip="203.0.113.50") as client:
        cid = await api.create(client)
    conversation = await api.conversation(cid)
    assert conversation.ip_hash is not None
    assert "203.0.113.50" not in conversation.ip_hash
    assert len(conversation.ip_hash) == 64


# --- 30 messages per conversation --------------------------------------------------------


async def test_message_cap_closes_gracefully_and_never_exceeds_30(api: Api) -> None:
    async with api.client() as client:
        cid = await api.create(client)
        # Greeting + 13 exchanges = 27 messages already stored.
        async with api.sessions() as session:
            base = datetime.now(UTC)
            for i in range(13):
                session.add_all(
                    [
                        Message(
                            conversation_id=cid,
                            role=MessageRole.USER,
                            content=f"detail {i}",
                            created_at=base + timedelta(seconds=2 * i + 1),
                        ),
                        Message(
                            conversation_id=cid,
                            role=MessageRole.ASSISTANT,
                            content=f"question {i}?",
                            created_at=base + timedelta(seconds=2 * i + 2),
                        ),
                    ]
                )
            await session.commit()
        api.provider._responses += [
            json.dumps({}),
            "Thanks, I have what I need. Muhammad will email you.",
            EXTRACTION,
            sample_prd(),
        ]
        events = await api.say(client, cid, "one more detail")
        assert events[-1] == {"type": "done", "ended": True}
        closing_prompt = api.provider.calls[1]["messages"][0]["content"]
        assert "The conversation is over" in closing_prompt
        again = await client.post(f"/api/conversations/{cid}/messages", json={"content": "hi"})
        assert again.status_code == 409
    async with api.sessions() as session:
        total = await session.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == cid)
        )
    assert total is not None and total <= MAX_MESSAGES
    assert (await api.conversation(cid)).status is ConversationStatus.DONE
    assert len(api.sender.sent) == 1


# --- token cap ----------------------------------------------------------------------------


async def test_token_cap_ends_gracefully_and_still_runs_the_pipeline(api: Api) -> None:
    async with api.client() as client:
        cid = await api.create(client)
        async with api.sessions() as session:
            conversation = await session.get(Conversation, cid)
            assert conversation is not None
            conversation.tokens_used = 1000  # the whole budget
            await session.commit()
        api.provider._responses += [EXTRACTION, sample_prd()]
        events = await api.say(client, cid, "I'm Sarah and I need an invoice bot")
    assert events[0] == {"type": "token", "text": prompts.TOKEN_LIMIT_CLOSING}
    assert events[-1] == {"type": "done", "ended": True}
    conversation = await api.conversation(cid)
    assert conversation.status is ConversationStatus.DONE  # pipeline ran on its own budget
    assert len(api.sender.sent) == 1


# --- CORS ----------------------------------------------------------------------------------


async def test_cors_allows_only_configured_origins(api: Api) -> None:
    allowed = get_settings().allowed_origins[0]
    async with api.client() as client:
        ok = await client.options(
            "/api/conversations",
            headers={"Origin": allowed, "Access-Control-Request-Method": "POST"},
        )
        bad = await client.options(
            "/api/conversations",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        delete = await client.options(
            "/api/conversations",
            headers={"Origin": allowed, "Access-Control-Request-Method": "DELETE"},
        )
    assert ok.headers.get("access-control-allow-origin") == allowed
    assert "access-control-allow-origin" not in bad.headers
    assert delete.status_code == 400


# --- input sanitising ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("I need a <b>bot</b><script>alert(1)</script>", "I need a botalert(1)"),
        ("**Urgent**: automate _invoices_ now", "Urgent: automate invoices now"),
        ("See [our site](https://x.example) ![logo](x.png)", "See our site logo"),
        ("# Title\n> quoted\n- item one\n- item two", "Title\nquoted\nitem one\nitem two"),
        ("```python\nprint(1)\n```", "print(1)"),
        ("my email is jake_r@mail_box.org", "my email is jake_r@mail_box.org"),
        ("price is 5*3 = 15, see snake_case_name", "price is 5*3 = 15, see snake_case_name"),
        ("bad\x00chars\x07 here", "badchars here"),
    ],
)
def test_sanitize_user_text(raw: str, clean: str) -> None:
    assert sanitize_user_text(raw) == clean


async def test_messages_are_stored_sanitised_and_markup_only_is_rejected(api: Api) -> None:
    async with api.client() as client:
        cid = await api.create(client)
        api.provider._responses += [json.dumps({}), "Got it. What else?"]
        await api.say(client, cid, "We need **invoice** <i>automation</i>")
        empty = await client.post(
            f"/api/conversations/{cid}/messages", json={"content": "<br><hr>"}
        )
    assert empty.status_code == 422
    async with api.sessions() as session:
        stored = await session.scalar(
            select(Message.content).where(
                Message.conversation_id == cid, Message.role == MessageRole.USER
            )
        )
    assert stored == "We need invoice automation"


# --- logging + cost --------------------------------------------------------------------------


def test_json_logs_carry_the_conversation_id() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(ContextFilter())
    handler.setFormatter(JSONFormatter())
    log = logging.getLogger("test.hardening")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        with conversation_context("abc-123"):
            log.info("inside %s", "context")
        log.info("outside")
    finally:
        log.removeHandler(handler)
    inside, outside = (json.loads(line) for line in stream.getvalue().splitlines())
    assert inside["message"] == "inside context"
    assert inside["conversation_id"] == "abc-123"
    assert inside["level"] == "INFO" and "ts" in inside
    assert "conversation_id" not in outside


def test_cost_estimates() -> None:
    usage = Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert estimate_cost("openai:gpt-4o-mini", usage) == pytest.approx(0.75)
    assert estimate_cost("groq:openai/gpt-oss-120b", usage) == 0
    assert estimate_cost("openai:some-new-model", usage) is None
    budget = TokenBudget(limit=10)
    budget.add(Usage(1, 1), 0.5)
    budget.add(Usage(1, 1), None)
    assert budget.cost_usd == 0.5 and not budget.cost_known


async def test_conversation_cost_accumulates_in_agent_state(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The default models are free, so give this one a price.
    monkeypatch.setitem(PRICES_PER_MTOK, "groq:openai/gpt-oss-120b", (1.0, 1.0))
    async with api.client() as client:
        cid = await api.create(client)
        api.provider._responses += [json.dumps({}), "Ok. Next?", json.dumps({}), "Sure. More?"]
        await api.say(client, cid, "first")
        first = (await api.conversation(cid)).agent_state or {}
        await api.say(client, cid, "second")
        second = (await api.conversation(cid)).agent_state or {}
    assert first["cost_usd"] > 0
    assert second["cost_usd"] == pytest.approx(first["cost_usd"] * 2)
    assert second["cost_known"] is True
