import pytest

from app.config import Settings
from app.llm.client import LLMClient
from app.pipeline.extractor import ExtractionFailed, extract_requirements, render_transcript
from app.schemas.transcript import TranscriptMessage
from tests.fakes import FakeProvider

TRANSCRIPT = [
    TranscriptMessage(role="assistant", content="Hi! What are you working on?"),
    TranscriptMessage(role="user", content="I'm Dana, we need an invoice bot."),
]


def _client(provider: FakeProvider) -> LLMClient:
    return LLMClient(Settings(llm_doc_model="openai:gpt-4o"), providers={"openai": provider})


def test_render_transcript_labels_speakers() -> None:
    assert render_transcript(TRANSCRIPT) == (
        "Assistant: Hi! What are you working on?\nClient: I'm Dana, we need an invoice bot."
    )


async def test_extracts_valid_requirements() -> None:
    provider = FakeProvider('{"name": "Dana", "problem_summary": "Needs an invoice bot."}')

    lead = await extract_requirements(TRANSCRIPT, _client(provider))

    assert lead.name == "Dana"
    assert lead.budget_range == "unknown"
    assert "Client: I'm Dana" in provider.calls[0]["messages"][-1]["content"]
    assert provider.calls[0]["temperature"] == 0


async def test_retries_once_with_the_validation_error() -> None:
    provider = FakeProvider('{"budget_range": "about 10k"}', '{"name": "Dana"}')

    lead = await extract_requirements(TRANSCRIPT, _client(provider))

    assert lead.name == "Dana"
    retry_messages = provider.calls[1]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": '{"budget_range": "about 10k"}'}
    assert "budget_range" in retry_messages[-1]["content"]


async def test_fails_after_second_invalid_output() -> None:
    provider = FakeProvider('{"email": "nope"}', '{"email": "still nope"}')

    with pytest.raises(ExtractionFailed):
        await extract_requirements(TRANSCRIPT, _client(provider))
    assert len(provider.calls) == 2
