"""Extraction and PRD scorers (SPEC section 14).

Fixture `expected` values are matched by type:
- str  -> exact match, case-insensitive (name, email, budget_range)
- list -> keywords for a free-text field; correct if the value contains any of them
- int  -> minimum number of entries (features)

Fixture `absent` lists fields the transcript never states; any value there is a hallucination.
"""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.pipeline.prd import missing_sections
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


# --- PRD scorers ---------------------------------------------------------------------

MERMAID_CHECKER = Path(__file__).parent / "mermaid" / "check.mjs"


class PRDScore(BaseModel):
    prd_sections: bool
    mermaid_valid: bool
    missing_sections: list[str] = Field(default_factory=list)
    mermaid_errors: list[str] = Field(default_factory=list)


class MermaidCheckerMissing(Exception):
    pass


async def parse_mermaid(sources: list[str]) -> list[str | None]:
    """Parse with the real mermaid parser: None for each valid source, else its error."""
    if not (MERMAID_CHECKER.parent / "node_modules").exists():
        raise MermaidCheckerMissing(f"run `npm ci --prefix {MERMAID_CHECKER.parent}` first")
    proc = await asyncio.create_subprocess_exec(
        "node",
        str(MERMAID_CHECKER),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(json.dumps(sources).encode())
    if proc.returncode != 0:
        raise RuntimeError(f"mermaid checker failed: {stderr.decode()[-500:]}")
    return [None if r["ok"] else r["error"] for r in json.loads(stdout)]


def score_prd(markdown: str, mermaid_errors: list[str | None]) -> PRDScore:
    """`mermaid_errors` is parse_mermaid's result for this PRD's mermaid_blocks()."""
    missing = missing_sections(markdown)
    errors = [e for e in mermaid_errors if e is not None]
    return PRDScore(
        prd_sections=not missing,
        mermaid_valid=bool(mermaid_errors) and not errors,
        missing_sections=missing,
        mermaid_errors=errors if mermaid_errors else ["no mermaid block"],
    )
