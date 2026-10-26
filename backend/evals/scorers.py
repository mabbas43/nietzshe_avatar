"""Extraction scorers (SPEC section 14).

Fixture `expected` values are matched by type:
- str  -> exact match, case-insensitive (name, email, budget_range)
- list -> keywords for a free-text field; correct if the value contains any of them
- int  -> minimum number of entries (features)

Fixture `absent` lists fields the transcript never states; any value there is a hallucination.
"""

import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.schemas.requirements import REQUIRED_FIELDS, LeadRequirements
from app.schemas.transcript import TranscriptMessage


class Fixture(BaseModel):
    id: str
    scenario: str
    transcript: list[TranscriptMessage]
    expected: dict[str, str | int | list[str]]
    absent: list[str] = Field(default_factory=list)


class ExtractionScore(BaseModel):
    schema_valid: bool
    field_recall: float | None  # None when the transcript has no required fields to recall
    hallucination: int
    missed: list[str] = Field(default_factory=list)
    hallucinated: list[str] = Field(default_factory=list)


def is_empty(value: Any) -> bool:
    return value is None or value == "unknown" or value == [] or value == ""


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _matches(actual: Any, expected: str | int | list[str]) -> bool:
    if is_empty(actual):
        return False
    if isinstance(expected, int):
        return isinstance(actual, list) and len(actual) >= expected
    if isinstance(expected, list):
        text = _normalise(str(actual))
        return any(keyword.lower() in text for keyword in expected)
    return _normalise(str(actual)) == _normalise(expected)


def _ungrounded(lead: LeadRequirements, transcript: list[TranscriptMessage]) -> list[str]:
    """Contact details must appear verbatim in what the visitor said."""
    said = _normalise(" ".join(m.content for m in transcript if m.role == "user"))
    problems = []
    if lead.email and lead.email.lower() not in said:
        problems.append("email")
    if lead.name and not all(part in said for part in _normalise(lead.name).split()):
        problems.append("name")
    return problems


def score_extraction(fixture: Fixture, output: dict[str, Any]) -> ExtractionScore:
    try:
        lead = LeadRequirements.model_validate(output)
    except ValidationError:
        return ExtractionScore(schema_valid=False, field_recall=0.0, hallucination=0)

    present = [f for f in REQUIRED_FIELDS if f in fixture.expected]
    missed = [f for f in present if not _matches(getattr(lead, f), fixture.expected[f])]
    hallucinated = [f for f in fixture.absent if not is_empty(getattr(lead, f))]
    hallucinated += [f for f in _ungrounded(lead, fixture.transcript) if f not in hallucinated]

    return ExtractionScore(
        schema_valid=True,
        field_recall=(len(present) - len(missed)) / len(present) if present else None,
        hallucination=len(hallucinated),
        missed=missed,
        hallucinated=hallucinated,
    )
