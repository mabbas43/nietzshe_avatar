"""Transcript -> LeadRequirements, using the doc model (SPEC section 10, extractor)."""

import logging

from app.agent import prompts
from app.llm.client import (
    ChatMessage,
    LLMClient,
    ModelRole,
    StructuredOutputError,
    TokenBudget,
)
from app.schemas.requirements import LeadRequirements
from app.schemas.transcript import TranscriptMessage

logger = logging.getLogger(__name__)

_SPEAKER = {"user": "Client", "assistant": "Assistant"}


class ExtractionFailed(Exception):
    """The output still didn't validate after one retry."""


def render_transcript(messages: list[TranscriptMessage]) -> str:
    return "\n".join(f"{_SPEAKER[m.role]}: {m.content}" for m in messages)


async def extract_requirements(
    messages: list[TranscriptMessage],
    llm: LLMClient,
    *,
    budget: TokenBudget | None = None,
) -> LeadRequirements:
    conversation: list[ChatMessage] = [
        {"role": "system", "content": prompts.EXTRACTOR_SYSTEM},
        {
            "role": "user",
            "content": prompts.EXTRACTOR_USER.format(transcript=render_transcript(messages)),
        },
    ]
    try:
        return await llm.structured(
            ModelRole.DOC, conversation, LeadRequirements, budget=budget, temperature=0
        )
    except StructuredOutputError as first:
        logger.warning("extraction failed validation, retrying once: %s", first)
        retry: list[ChatMessage] = [
            *conversation,
            {"role": "assistant", "content": first.raw},
            {"role": "user", "content": prompts.EXTRACTOR_RETRY.format(error=first)},
        ]
        try:
            return await llm.structured(
                ModelRole.DOC, retry, LeadRequirements, budget=budget, temperature=0
            )
        except StructuredOutputError as second:
            raise ExtractionFailed(str(second)) from second
