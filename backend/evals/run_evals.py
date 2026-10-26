"""Run the extraction evals against the real doc model: `uv run python -m evals.run_evals`.

Prints a table, writes evals/results/{timestamp}.json, and exits non-zero if the
v1 pass bar (SPEC section 14) is missed.
"""

import asyncio
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.llm.client import LLMClient, LLMError
from app.pipeline.extractor import ExtractionFailed, extract_requirements
from evals.scorers import ExtractionScore, Fixture, score_extraction

EVALS_DIR = Path(__file__).parent
FIXTURES_DIR = EVALS_DIR / "fixtures"
RESULTS_DIR = EVALS_DIR / "results"

RECALL_BAR = 0.85
CONCURRENCY = 5


def load_fixtures() -> list[Fixture]:
    return [
        Fixture.model_validate_json(path.read_text())
        for path in sorted(FIXTURES_DIR.glob("*.json"))
    ]


async def run_fixture(
    fixture: Fixture, llm: LLMClient, limit: asyncio.Semaphore
) -> tuple[ExtractionScore, dict[str, Any] | None, str | None]:
    budget = llm.new_budget()
    async with limit:
        try:
            lead = await extract_requirements(fixture.transcript, llm, budget=budget)
        except ExtractionFailed as exc:
            return (
                ExtractionScore(schema_valid=False, field_recall=0.0, hallucination=0),
                None,
                str(exc),
            )
    output = lead.model_dump(mode="json")
    return score_extraction(fixture, output), output, None


def summarise(scores: list[ExtractionScore]) -> dict[str, Any]:
    recalls = [s.field_recall for s in scores if s.field_recall is not None]
    avg_recall = sum(recalls) / len(recalls) if recalls else 0.0
    schema_valid = sum(s.schema_valid for s in scores) / len(scores)
    hallucinations = sum(s.hallucination for s in scores)
    return {
        "field_recall_avg": round(avg_recall, 3),
        "hallucination_total": hallucinations,
        "schema_valid_rate": schema_valid,
        "passed": avg_recall >= RECALL_BAR and hallucinations == 0 and schema_valid == 1.0,
    }


def print_table(
    fixtures: list[Fixture], scores: list[ExtractionScore], summary: dict[str, Any]
) -> None:
    header = f"{'fixture':<26} {'valid':<6} {'recall':<7} {'halluc':<7} notes"
    print(header)
    print("-" * len(header))
    for fixture, score in zip(fixtures, scores, strict=True):
        recall = "n/a" if score.field_recall is None else f"{score.field_recall:.2f}"
        notes = []
        if score.missed:
            notes.append("missed: " + ", ".join(score.missed))
        if score.hallucinated:
            notes.append("invented: " + ", ".join(score.hallucinated))
        print(
            f"{fixture.id:<26} {'yes' if score.schema_valid else 'NO':<6} "
            f"{recall:<7} {score.hallucination:<7} {'; '.join(notes)}"
        )
    print("-" * len(header))
    print(
        f"field_recall avg {summary['field_recall_avg']:.3f} (bar {RECALL_BAR})  "
        f"hallucination {summary['hallucination_total']} (bar 0)  "
        f"schema_valid {summary['schema_valid_rate']:.0%} (bar 100%)  "
        f"=> {'PASS' if summary['passed'] else 'FAIL'}"
    )


async def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    settings = get_settings()
    llm = LLMClient(settings)
    fixtures = load_fixtures()
    limit = asyncio.Semaphore(CONCURRENCY)

    try:
        results = await asyncio.gather(*(run_fixture(f, llm, limit) for f in fixtures))
    except LLMError as exc:
        print(f"LLM call failed: {exc}", file=sys.stderr)
        return 2

    scores = [score for score, _, _ in results]
    summary = summarise(scores)
    print_table(fixtures, scores, summary)

    RESULTS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS_DIR / f"{timestamp}.json"
    path.write_text(
        json.dumps(
            {
                "timestamp": timestamp,
                "doc_model": settings.llm_doc_model,
                "summary": summary,
                "fixtures": [
                    {"id": f.id, "score": s.model_dump(), "output": out, "error": err}
                    for f, (s, out, err) in zip(fixtures, results, strict=True)
                ],
            },
            indent=2,
        )
        + "\n"
    )
    print(f"results: {path.relative_to(EVALS_DIR.parent)}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
