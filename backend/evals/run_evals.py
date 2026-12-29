"""Run the extraction + PRD evals against the real doc model: `uv run python -m evals.run_evals`.

Prints a table, writes evals/results/{timestamp}.json plus each PRD as
evals/results/{timestamp}/prd-{fixture}.md, and exits non-zero if the v1 pass bar
(SPEC section 14) is missed.
"""

import asyncio
import json
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.llm.client import LLMClient, LLMError
from app.pipeline.extractor import ExtractionFailed, extract_requirements
from app.pipeline.prd import generate_prd, mermaid_blocks
from evals.scorers import (
    ExtractionScore,
    Fixture,
    MermaidCheckerMissing,
    PRDScore,
    parse_mermaid,
    score_extraction,
    score_prd,
)

EVALS_DIR = Path(__file__).parent
FIXTURES_DIR = EVALS_DIR / "fixtures"
RESULTS_DIR = EVALS_DIR / "results"

RECALL_BAR = 0.85
CONCURRENCY = 1  # free-tier quotas are per minute; raise it for paid models


@dataclass
class FixtureResult:
    fixture: Fixture
    extraction: ExtractionScore
    output: dict[str, Any] | None = None
    prd: str | None = None
    prd_score: PRDScore | None = None
    error: str | None = None


def load_fixtures() -> list[Fixture]:
    return [
        Fixture.model_validate_json(path.read_text())
        for path in sorted(FIXTURES_DIR.glob("*.json"))
    ]


async def run_fixture(fixture: Fixture, llm: LLMClient, limit: asyncio.Semaphore) -> FixtureResult:
    budget = llm.new_budget()
    async with limit:
        try:
            lead = await extract_requirements(fixture.transcript, llm, budget=budget)
        except ExtractionFailed as exc:
            failed = ExtractionScore(schema_valid=False, field_recall=0.0, hallucination=0)
            return FixtureResult(fixture, failed, error=str(exc))
        prd = await generate_prd(lead, llm, budget=budget)
    output = lead.model_dump(mode="json")
    return FixtureResult(fixture, score_extraction(fixture, output), output, prd)


async def score_prds(results: list[FixtureResult]) -> None:
    """Parse every Mermaid block in one checker run, then score each PRD."""
    with_prd = [r for r in results if r.prd is not None]
    blocks = [mermaid_blocks(r.prd or "") for r in with_prd]
    errors = await parse_mermaid([b for per_prd in blocks for b in per_prd])
    start = 0
    for result, per_prd in zip(with_prd, blocks, strict=True):
        result.prd_score = score_prd(result.prd or "", errors[start : start + len(per_prd)])
        start += len(per_prd)


def summarise(results: list[FixtureResult]) -> dict[str, Any]:
    scores = [r.extraction for r in results]
    recalls = [s.field_recall for s in scores if s.field_recall is not None]
    avg_recall = sum(recalls) / len(recalls) if recalls else 0.0
    schema_valid = sum(s.schema_valid for s in scores) / len(scores)
    hallucinations = sum(s.hallucination for s in scores)
    prd_scores = [r.prd_score for r in results]
    prd_sections = sum(bool(p and p.prd_sections) for p in prd_scores) / len(results)
    mermaid_valid = sum(bool(p and p.mermaid_valid) for p in prd_scores) / len(results)
    return {
        "field_recall_avg": round(avg_recall, 3),
        "hallucination_total": hallucinations,
        "schema_valid_rate": schema_valid,
        "prd_sections_rate": prd_sections,
        "mermaid_valid_rate": mermaid_valid,
        "passed": avg_recall >= RECALL_BAR
        and hallucinations == 0
        and schema_valid == 1.0
        and prd_sections == 1.0
        and mermaid_valid == 1.0,
    }


def _yes(value: bool | None) -> str:
    return "-" if value is None else "yes" if value else "NO"


def print_table(results: list[FixtureResult], summary: dict[str, Any]) -> None:
    header = (
        f"{'fixture':<26} {'valid':<6} {'recall':<7} {'halluc':<7} "
        f"{'sections':<9} {'mermaid':<8} notes"
    )
    print(header)
    print("-" * len(header))
    for r in results:
        score, prd = r.extraction, r.prd_score
        recall = "n/a" if score.field_recall is None else f"{score.field_recall:.2f}"
        notes = []
        if score.missed:
            notes.append("missed: " + ", ".join(score.missed))
        if score.hallucinated:
            notes.append("invented: " + ", ".join(score.hallucinated))
        if prd and prd.missing_sections:
            notes.append("no section: " + ", ".join(prd.missing_sections))
        if prd and prd.mermaid_errors:
            notes.append("mermaid: " + "; ".join(prd.mermaid_errors)[:80])
        if r.error:
            notes.append(r.error[:80])
        print(
            f"{r.fixture.id:<26} {_yes(score.schema_valid):<6} {recall:<7} "
            f"{score.hallucination:<7} {_yes(prd.prd_sections if prd else None):<9} "
            f"{_yes(prd.mermaid_valid if prd else None):<8} {'; '.join(notes)}"
        )
    print("-" * len(header))
    print(
        f"field_recall avg {summary['field_recall_avg']:.3f} (bar {RECALL_BAR})  "
        f"hallucination {summary['hallucination_total']} (bar 0)  "
        f"schema_valid {summary['schema_valid_rate']:.0%}  "
        f"prd_sections {summary['prd_sections_rate']:.0%}  "
        f"mermaid {summary['mermaid_valid_rate']:.0%} (bars 100%)  "
        f"=> {'PASS' if summary['passed'] else 'FAIL'}"
    )


def write_results(results: list[FixtureResult], summary: dict[str, Any], doc_model: str) -> Path:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    prd_dir = RESULTS_DIR / timestamp
    prd_dir.mkdir(parents=True)
    for r in results:
        if r.prd is not None:
            (prd_dir / f"prd-{r.fixture.id}.md").write_text(r.prd + "\n")
    path = RESULTS_DIR / f"{timestamp}.json"
    path.write_text(
        json.dumps(
            {
                "timestamp": timestamp,
                "doc_model": doc_model,
                "summary": summary,
                "fixtures": [
                    {
                        "id": r.fixture.id,
                        "extraction_score": r.extraction.model_dump(),
                        "prd_score": r.prd_score.model_dump() if r.prd_score else None,
                        "output": r.output,
                        "error": r.error,
                    }
                    for r in results
                ],
            },
            indent=2,
        )
        + "\n"
    )
    return path


async def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    settings = get_settings()
    llm = LLMClient(settings)
    limit = asyncio.Semaphore(CONCURRENCY)

    try:
        results = list(await asyncio.gather(*(run_fixture(f, llm, limit) for f in load_fixtures())))
        await score_prds(results)
    except LLMError as exc:
        print(f"LLM call failed: {exc}", file=sys.stderr)
        return 2
    except MermaidCheckerMissing as exc:
        print(f"Mermaid checker not installed: {exc}", file=sys.stderr)
        return 2

    summary = summarise(results)
    print_table(results, summary)
    path = write_results(results, summary, settings.llm_doc_model)
    print(f"results: {path.relative_to(EVALS_DIR.parent)} (PRDs in {path.with_suffix('').name}/)")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
