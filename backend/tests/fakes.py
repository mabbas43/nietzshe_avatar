from collections.abc import AsyncIterator
from typing import Any

from app.llm.client import ChatMessage, ProviderResponse, Usage
from app.pipeline.notify import Email, EmailError
from app.pipeline.prd import PRD_SECTIONS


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

    async def stream(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float | None = None,
        usage_out: list[Usage],
    ) -> AsyncIterator[str]:
        self.calls.append(
            {"model": model, "messages": messages, "json_schema": None, "temperature": temperature}
        )
        text = self._responses.pop(0)
        try:
            # Word-sized deltas, like a real stream.
            for i, word in enumerate(text.split(" ")):
                yield word if i == 0 else " " + word
        finally:
            usage_out.append(self._usage)


class FakeSender:
    """Records sent emails; fails the first `fail_times` sends."""

    def __init__(self, fail_times: int = 0) -> None:
        self.sent: list[Email] = []
        self._fail_times = fail_times

    async def send(self, email: Email) -> None:
        if self._fail_times > 0:
            self._fail_times -= 1
            raise EmailError("simulated Resend outage")
        self.sent.append(email)


def sample_prd() -> str:
    sections = "\n\n".join(f"## {i}. {name}\nText." for i, name in enumerate(PRD_SECTIONS, 1))
    return f"# Test PRD\n\n{sections}\n\n```mermaid\nflowchart LR\n  A --> B\n```"
