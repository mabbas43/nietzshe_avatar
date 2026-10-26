from evals.run_evals import load_fixtures
from evals.scorers import Fixture, parse_mermaid, score_extraction, score_prd

FIXTURE = Fixture.model_validate(
    {
        "id": "t",
        "scenario": "test",
        "transcript": [
            {"role": "assistant", "content": "Hi, who are you?"},
            {"role": "user", "content": "Ana Lima, ana@x.io. We copy orders into Excel by hand."},
        ],
        "expected": {
            "name": "Ana Lima",
            "email": "ana@x.io",
            "current_workflow": ["excel"],
            "features": 1,
        },
        "absent": ["budget_range", "company"],
    }
)

GOOD = {
    "name": "ana lima",
    "email": "ana@x.io",
    "current_workflow": "Copies orders into Excel manually.",
    "features": [{"name": "Import", "description": "Import orders", "priority": "must"}],
}


def test_all_fixtures_load_and_cover_the_spec_scenarios() -> None:
    fixtures = load_fixtures()

    assert len(fixtures) >= 10
    assert len({f.id for f in fixtures}) == len(fixtures)


def test_perfect_output_scores_full_recall_and_no_hallucination() -> None:
    score = score_extraction(FIXTURE, GOOD)

    assert score.schema_valid
    assert score.field_recall == 1.0
    assert score.hallucination == 0


def test_missing_and_wrong_fields_lower_recall() -> None:
    score = score_extraction(FIXTURE, {**GOOD, "email": None, "current_workflow": "Uses paper."})

    assert score.field_recall == 0.5
    assert sorted(score.missed) == ["current_workflow", "email"]


def test_filled_absent_field_is_a_hallucination() -> None:
    score = score_extraction(FIXTURE, {**GOOD, "budget_range": "5k-15k"})

    assert score.hallucinated == ["budget_range"]


def test_contact_details_not_in_transcript_are_hallucinations() -> None:
    score = score_extraction(FIXTURE, {**GOOD, "name": "Ana Souza", "email": "ana@y.io"})

    assert set(score.hallucinated) == {"email", "name"}


def test_invalid_output_is_not_schema_valid() -> None:
    score = score_extraction(FIXTURE, {"budget_range": "lots"})

    assert not score.schema_valid


async def test_mermaid_checker_parses_valid_and_rejects_broken() -> None:
    errors = await parse_mermaid(["flowchart LR\n  A --> B", "flowchart LR\n  A[x --> "])

    assert errors[0] is None
    assert errors[1] is not None


def test_score_prd_requires_a_mermaid_block() -> None:
    score = score_prd("## 1. Summary", [])

    assert not score.prd_sections
    assert not score.mermaid_valid
    assert score.mermaid_errors == ["no mermaid block"]
