from typing import Any

from app.llm.client import ChatMessage, ProviderResponse, Usage


class FakeProvider:
    """Returns canned responses in order and records every call."""

    def __init__(self, *responses: str, usage: Usage | None = None) -> None:
        self._responses = list(responses)
        self._usage = usage or Usage(prompt_tokens=10, completion_tokens=5)
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> ProviderResponse:
        self.calls.append(
            {
                "model": model,
                "messages": messages,
                "json_schema": json_schema,
                "temperature": temperature,
            }
        )
        return ProviderResponse(text=self._responses.pop(0), usage=self._usage)
