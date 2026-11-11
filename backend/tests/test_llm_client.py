import pytest
from pydantic import BaseModel

from app.config import Settings
from app.llm.client import (
    LLMClient,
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
        "llm_chat_model": "deepseek:deepseek-chat",
        "llm_doc_model": "openai:gpt-4o",
        "max_tokens_per_conversation": 100,
    }
    return Settings(**{**base, **overrides})  # type: ignore[arg-type]


def test_parse_model() -> None:
    assert parse_model("deepseek:deepseek-chat") == ("deepseek", "deepseek-chat")
    with pytest.raises(ValueError):
        parse_model("gpt-4o")


async def test_routes_roles_to_their_configured_provider_and_model() -> None:
    chat, doc = FakeProvider("hi"), FakeProvider("doc")
    client = LLMClient(_settings(), providers={"deepseek": chat, "openai": doc})

    assert await client.complete(ModelRole.CHAT, [{"role": "user", "content": "x"}]) == "hi"
    assert await client.complete(ModelRole.DOC, [{"role": "user", "content": "x"}]) == "doc"
    assert chat.calls[0]["model"] == "deepseek-chat"
    assert doc.calls[0]["model"] == "gpt-4o"


async def test_counts_tokens_against_the_budget() -> None:
    provider = FakeProvider("a", "b", usage=Usage(prompt_tokens=30, completion_tokens=20))
    client = LLMClient(_settings(), providers={"deepseek": provider})
    budget = client.new_budget()

    await client.complete(ModelRole.CHAT, [], budget=budget)
    await client.complete(ModelRole.CHAT, [], budget=budget)

    assert budget.used == 100
    assert len(budget.calls) == 2


async def test_refuses_to_call_once_the_budget_is_spent() -> None:
    provider = FakeProvider("never")
    client = LLMClient(_settings(), providers={"deepseek": provider})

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
    client = LLMClient(_settings(), providers={"deepseek": provider})
    budget = TokenBudget(limit=100)
    chunks = [c async for c in client.stream(ModelRole.CHAT, [], budget=budget)]
    assert "".join(chunks) == "Hello there friend."
    assert len(chunks) > 1
    assert budget.used == 10


async def test_stream_refuses_once_the_budget_is_spent() -> None:
    client = LLMClient(_settings(), providers={"deepseek": FakeProvider("x")})
    with pytest.raises(TokenLimitExceeded):
        async for _ in client.stream(ModelRole.CHAT, [], budget=TokenBudget(limit=5, used=5)):
            pass
