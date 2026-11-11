"""Provider-agnostic LLM client. Every LLM call in the app goes through `LLMClient`.

Models are configured as "<provider>:<model>" strings (LLM_CHAT_MODEL / LLM_DOC_MODEL).
OpenAI and DeepSeek both speak the OpenAI chat-completions protocol, so one adapter
covers both; only the base URL, key and structured-output support differ.
"""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import openai
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

ChatMessage = dict[str, str]


class ModelRole(StrEnum):
    CHAT = "chat"  # live conversation: fast and cheap
    DOC = "doc"  # extraction + PRD: stronger


class LLMError(Exception):
    """The provider call failed or returned nothing usable."""


class TokenLimitExceeded(Exception):
    """The conversation has used up its token budget."""


class StructuredOutputError(Exception):
    """The model's output did not validate against the requested schema."""

    def __init__(self, raw: str, error: ValidationError) -> None:
        super().__init__(str(error))
        self.raw = raw
        self.error = error


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


# USD per 1M tokens (input, output), keyed by "<provider>:<model>". Estimates for cost
# logging only: check the providers' pricing pages and update when they change. Unknown
# models are logged with cost "unknown" rather than guessed.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "deepseek:deepseek-chat": (0.28, 0.42),
    "openai:gpt-4o": (2.50, 10.00),
    "openai:gpt-4o-mini": (0.15, 0.60),
    "openai:gpt-4.1": (2.00, 8.00),
    "openai:gpt-4.1-mini": (0.40, 1.60),
}


def estimate_cost(model_spec: str, usage: Usage) -> float | None:
    prices = PRICES_PER_MTOK.get(model_spec)
    if prices is None:
        return None
    return (usage.prompt_tokens * prices[0] + usage.completion_tokens * prices[1]) / 1_000_000


@dataclass
class TokenBudget:
    """Running token count (and estimated cost) for one conversation or pipeline run."""

    limit: int
    used: int = 0
    calls: list[Usage] = field(default_factory=list)
    cost_usd: float = 0.0
    cost_known: bool = True  # False once any call used a model missing from the price table

    def check(self) -> None:
        if self.used >= self.limit:
            raise TokenLimitExceeded(f"used {self.used} of {self.limit} tokens")

    def add(self, usage: Usage, cost: float | None = None) -> None:
        self.used += usage.total_tokens
        self.calls.append(usage)
        if cost is None:
            self.cost_known = False
        else:
            self.cost_usd += cost


@dataclass(frozen=True)
class ProviderResponse:
    text: str
    usage: Usage


class LLMProvider(Protocol):
    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> ProviderResponse: ...

    def stream(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float | None = None,
        usage_out: list[Usage],
    ) -> AsyncIterator[str]:
        """Yield text deltas; append the call's Usage to `usage_out` once it's known."""
        ...


class OpenAICompatibleProvider:
    def __init__(self, *, api_key: str, base_url: str | None, supports_json_schema: bool) -> None:
        self._client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)
        self._supports_json_schema = supports_json_schema

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> ProviderResponse:
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        if json_schema is not None:
            if self._supports_json_schema:
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "output", "schema": json_schema},
                }
            else:
                # JSON mode only: the schema itself is in the prompt (see LLMClient.structured).
                kwargs["response_format"] = {"type": "json_object"}
        try:
            response = await self._client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                **kwargs,
            )
        except openai.OpenAIError as exc:
            raise LLMError(f"{model}: {exc}") from exc

        text = response.choices[0].message.content if response.choices else None
        if not text:
            raise LLMError(f"{model}: empty response")
        usage = response.usage
        return ProviderResponse(
            text=text,
            usage=Usage(
                prompt_tokens=usage.prompt_tokens if usage else 0,
                completion_tokens=usage.completion_tokens if usage else 0,
            ),
        )

    async def stream(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float | None = None,
        usage_out: list[Usage],
    ) -> AsyncIterator[str]:
        kwargs: dict[str, Any] = {}
        if temperature is not None:
            kwargs["temperature"] = temperature
        usage = Usage()
        try:
            chunks = await self._client.chat.completions.create(  # type: ignore[call-overload]
                model=model,
                messages=messages,
                stream=True,
                stream_options={"include_usage": True},
                **kwargs,
            )
            async for chunk in chunks:
                if chunk.usage is not None:
                    usage = Usage(
                        prompt_tokens=chunk.usage.prompt_tokens,
                        completion_tokens=chunk.usage.completion_tokens,
                    )
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except openai.OpenAIError as exc:
            raise LLMError(f"{model}: {exc}") from exc
        finally:
            usage_out.append(usage)


def _build_provider(name: str, settings: Settings) -> LLMProvider:
    if name == "openai":
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key, base_url=None, supports_json_schema=True
        )
    if name == "deepseek":
        return OpenAICompatibleProvider(
            api_key=settings.deepseek_api_key,
            base_url="https://api.deepseek.com",
            supports_json_schema=False,
        )
    raise ValueError(f"unknown LLM provider {name!r} (expected 'openai' or 'deepseek')")


def parse_model(spec: str) -> tuple[str, str]:
    provider, sep, model = spec.partition(":")
    if not sep or not provider or not model:
        raise ValueError(f"model must be '<provider>:<model>', got {spec!r}")
    return provider, model


class LLMClient:
    def __init__(
        self,
        settings: Settings | None = None,
        providers: dict[str, LLMProvider] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._providers: dict[str, LLMProvider] = dict(providers or {})

    @property
    def max_tokens_per_conversation(self) -> int:
        return self._settings.max_tokens_per_conversation

    def new_budget(self) -> TokenBudget:
        return TokenBudget(limit=self.max_tokens_per_conversation)

    def _spec(self, role: ModelRole) -> str:
        return (
            self._settings.llm_chat_model
            if role is ModelRole.CHAT
            else self._settings.llm_doc_model
        )

    def _resolve(self, role: ModelRole) -> tuple[LLMProvider, str]:
        provider_name, model = parse_model(self._spec(role))
        if provider_name not in self._providers:
            self._providers[provider_name] = _build_provider(provider_name, self._settings)
        return self._providers[provider_name], model

    def _record(self, role: ModelRole, usage: Usage, budget: TokenBudget | None, kind: str) -> None:
        cost = estimate_cost(self._spec(role), usage)
        if budget is not None:
            budget.add(usage, cost)
        logger.info(
            "llm %s role=%s model=%s prompt_tokens=%d completion_tokens=%d cost_usd=%s",
            kind,
            role.value,
            self._spec(role),
            usage.prompt_tokens,
            usage.completion_tokens,
            "unknown" if cost is None else f"{cost:.6f}",
        )

    async def complete(
        self,
        role: ModelRole,
        messages: list[ChatMessage],
        *,
        budget: TokenBudget | None = None,
        temperature: float | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        if budget is not None:
            budget.check()
        provider, model = self._resolve(role)
        response = await provider.complete(
            model=model, messages=messages, json_schema=json_schema, temperature=temperature
        )
        self._record(role, response.usage, budget, "call")
        return response.text

    async def stream(
        self,
        role: ModelRole,
        messages: list[ChatMessage],
        *,
        budget: TokenBudget | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        """Stream text deltas. Usage is added to `budget` when the stream ends or is closed."""
        if budget is not None:
            budget.check()
        provider, model = self._resolve(role)
        usage_out: list[Usage] = []
        try:
            async for delta in provider.stream(
                model=model, messages=messages, temperature=temperature, usage_out=usage_out
            ):
                yield delta
        finally:
            usage = usage_out[0] if usage_out else Usage()
            self._record(role, usage, budget, "stream")

    async def structured[T: BaseModel](
        self,
        role: ModelRole,
        messages: list[ChatMessage],
        schema: type[T],
        *,
        budget: TokenBudget | None = None,
        temperature: float | None = None,
    ) -> T:
        """One call, output forced to `schema`. Raises StructuredOutputError if it doesn't validate.

        Retrying is the caller's decision (the extractor retries once with the error).
        """
        json_schema = schema.model_json_schema()
        # The schema also goes in the prompt: providers without json_schema support
        # (DeepSeek) only get JSON mode, and JSON mode requires "JSON" in the prompt.
        schema_message: ChatMessage = {
            "role": "system",
            "content": "Respond with a single JSON object matching this JSON schema:\n"
            + json.dumps(json_schema),
        }
        raw = await self.complete(
            role,
            [schema_message, *messages],
            budget=budget,
            temperature=temperature,
            json_schema=json_schema,
        )
        try:
            return schema.model_validate_json(raw)
        except ValidationError as exc:
            raise StructuredOutputError(raw, exc) from exc
