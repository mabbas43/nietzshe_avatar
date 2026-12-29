from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.llm import client as client_module
from app.llm.client import (
    LLMClient,
    LLMError,
    LLMRateLimited,
    ModelRole,
    StructuredOutputError,
    TokenBudget,
    TokenLimitExceeded,
    Usage,
    parse_model,
)
from tests.fakes import FakeProvider


class Answer(BaseModel):
    value: int


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "llm_chat_model": "groq:openai/gpt-oss-120b",
        "llm_doc_model": "openai:gpt-4o",
        "max_tokens_per_conversation": 100,
    }
    return Settings(**{**base, **overrides})  # type: ignore[arg-type]


def test_parse_model() -> None:
    assert parse_model("groq:openai/gpt-oss-120b") == ("groq", "openai/gpt-oss-120b")
    with pytest.raises(ValueError):
        parse_model("gpt-4o")


async def test_routes_roles_to_their_configured_provider_and_model() -> None:
    chat, doc = FakeProvider("hi"), FakeProvider("doc")
    client = LLMClient(_settings(), providers={"groq": chat, "openai": doc})

    assert await client.complete(ModelRole.CHAT, [{"role": "user", "content": "x"}]) == "hi"
    assert await client.complete(ModelRole.DOC, [{"role": "user", "content": "x"}]) == "doc"
    assert chat.calls[0]["model"] == "openai/gpt-oss-120b"
    assert doc.calls[0]["model"] == "gpt-4o"


async def test_counts_tokens_against_the_budget() -> None:
    provider = FakeProvider("a", "b", usage=Usage(prompt_tokens=30, completion_tokens=20))
    client = LLMClient(_settings(), providers={"groq": provider})
    budget = client.new_budget()

    await client.complete(ModelRole.CHAT, [], budget=budget)
    await client.complete(ModelRole.CHAT, [], budget=budget)

    assert budget.used == 100
    assert len(budget.calls) == 2


async def test_refuses_to_call_once_the_budget_is_spent() -> None:
    provider = FakeProvider("never")
    client = LLMClient(_settings(), providers={"groq": provider})

    with pytest.raises(TokenLimitExceeded):
        await client.complete(ModelRole.CHAT, [], budget=TokenBudget(limit=100, used=100))
    assert provider.calls == []


async def test_structured_validates_output_and_sends_schema() -> None:
    provider = FakeProvider('{"value": 3}')
    client = LLMClient(_settings(), providers={"openai": provider})

    answer = await client.structured(ModelRole.DOC, [], Answer)

    assert answer == Answer(value=3)
    assert provider.calls[0]["json_schema"] == Answer.model_json_schema()
    assert "JSON schema" in provider.calls[0]["messages"][0]["content"]


async def test_structured_raises_with_raw_output_on_invalid_json() -> None:
    client = LLMClient(_settings(), providers={"openai": FakeProvider('{"value": "x"}')})

    with pytest.raises(StructuredOutputError) as exc_info:
        await client.structured(ModelRole.DOC, [], Answer)
    assert exc_info.value.raw == '{"value": "x"}'


async def test_stream_yields_text_and_counts_usage() -> None:
    provider = FakeProvider(
        "Hello there friend.", usage=Usage(prompt_tokens=7, completion_tokens=3)
    )
    client = LLMClient(_settings(), providers={"groq": provider})
    budget = TokenBudget(limit=100)
    chunks = [c async for c in client.stream(ModelRole.CHAT, [], budget=budget)]
    assert "".join(chunks) == "Hello there friend."
    assert len(chunks) > 1
    assert budget.used == 10


async def test_stream_refuses_once_the_budget_is_spent() -> None:
    client = LLMClient(_settings(), providers={"groq": FakeProvider("x")})
    with pytest.raises(TokenLimitExceeded):
        async for _ in client.stream(ModelRole.CHAT, [], budget=TokenBudget(limit=5, used=5)):
            pass


class FailingProvider(FakeProvider):
    """Raises `error` for the first `times` calls; a stream first yields `partial` if given."""

    def __init__(
        self, error: LLMError, *responses: str, times: int = 99, partial: str = ""
    ) -> None:
        super().__init__(*responses)
        self.error, self.times, self.partial = error, times, partial
        self.attempts = 0

    async def complete(self, **kwargs: Any) -> Any:
        self.attempts += 1
        if self.attempts <= self.times:
            raise self.error
        return await super().complete(**kwargs)

    async def stream(self, **kwargs: Any) -> AsyncIterator[str]:
        self.attempts += 1
        if self.partial:
            yield self.partial
        raise self.error


CHAIN = {"llm_chat_model": "groq:a, gemini:b", "llm_doc_model": "groq:a,gemini:b"}


async def test_falls_back_to_the_next_model() -> None:
    backup = FakeProvider("saved", "saved stream")
    client = LLMClient(
        _settings(**CHAIN),
        providers={"groq": FailingProvider(LLMRateLimited("429")), "gemini": backup},
    )
    assert await client.complete(ModelRole.CHAT, []) == "saved"
    assert "".join([d async for d in client.stream(ModelRole.CHAT, [])]) == "saved stream"
    assert [c["model"] for c in backup.calls] == ["b", "b"]


async def test_stream_does_not_restart_once_text_was_sent() -> None:
    backup = FakeProvider("never")
    broken = FailingProvider(LLMError("cut off"), partial="Hel")
    client = LLMClient(_settings(**CHAIN), providers={"groq": broken, "gemini": backup})
    received = []
    with pytest.raises(LLMError):
        async for delta in client.stream(ModelRole.CHAT, []):
            received.append(delta)
    assert received == ["Hel"]
    assert backup.calls == []


async def test_only_doc_calls_wait_out_a_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(client_module.asyncio, "sleep", fake_sleep)
    settings = _settings(llm_chat_model="groq:a", llm_doc_model="groq:a")

    limited = FailingProvider(LLMRateLimited("429"), "prd", times=1)
    client = LLMClient(settings, providers={"groq": limited})
    assert await client.complete(ModelRole.DOC, []) == "prd"
    assert waits == [client_module.RATE_LIMIT_WAIT_SECONDS]

    chat = FailingProvider(LLMRateLimited("429"))
    with pytest.raises(LLMRateLimited):
        await LLMClient(settings, providers={"groq": chat}).complete(ModelRole.CHAT, [])
    assert chat.attempts == 1 and len(waits) == 1


async def test_skips_providers_without_a_key() -> None:
    backup = FakeProvider("ok")
    settings = _settings(**CHAIN, groq_api_key="")
    assert await LLMClient(settings, providers={"gemini": backup}).complete(ModelRole.CHAT, []) == (
        "ok"
    )
    with pytest.raises(LLMError, match="no API key"):
        await LLMClient(_settings(llm_chat_model="groq:a", groq_api_key="")).complete(
            ModelRole.CHAT, []
        )
