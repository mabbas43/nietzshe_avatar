from app.config import Settings
from app.llm.client import LLMClient
from app.pipeline.prd import (
    PRD_SECTIONS,
    generate_prd,
    mermaid_blocks,
    missing_sections,
    structural_problems,
)
from app.schemas.requirements import LeadRequirements
from tests.fakes import FakeProvider

DIAGRAM = "```mermaid\nflowchart LR\n  A[Inbox] --> B[Extractor]\n```"


def _prd(sections: tuple[str, ...] = PRD_SECTIONS, diagram: str = DIAGRAM) -> str:
    body = [f"## {i}. {name}\nText." for i, name in enumerate(sections, start=1)]
    return "# Invoice automation\n\n" + "\n\n".join(body) + "\n\n" + diagram


def _client(provider: FakeProvider) -> LLMClient:
    return LLMClient(Settings(llm_doc_model="openai:gpt-4o"), providers={"openai": provider})


def test_complete_prd_has_no_problems() -> None:
    assert structural_problems(_prd()) == []


def test_section_matching_ignores_numbering_and_suffixes() -> None:
    text = "## 2. Problem and Current Workflow\n## 10. Open questions for the client"

    missing = missing_sections(text)

    assert "Problem & current workflow" not in missing
    assert "Open questions" not in missing


def test_reports_missing_sections_and_mermaid() -> None:
    problems = structural_problems(_prd(sections=PRD_SECTIONS[:-1], diagram=""))

    assert 'missing section "Open questions"' in problems
    assert any("mermaid" in p for p in problems)


def test_extracts_mermaid_blocks() -> None:
    assert mermaid_blocks(_prd()) == ["flowchart LR\n  A[Inbox] --> B[Extractor]"]


async def test_generates_prd_from_requirements_json() -> None:
    provider = FakeProvider(_prd())

    prd = await generate_prd(LeadRequirements(name="Sarah"), _client(provider))

    assert prd.startswith("# Invoice automation")
    assert '"name": "Sarah"' in provider.calls[0]["messages"][-1]["content"]


async def test_strips_a_fence_wrapped_around_the_whole_prd() -> None:
    provider = FakeProvider("```markdown\n" + _prd() + "\n```")

    prd = await generate_prd(LeadRequirements(), _client(provider))

    assert prd.startswith("# Invoice automation")


async def test_retries_once_with_the_problems_then_returns_best_effort() -> None:
    incomplete = _prd(sections=PRD_SECTIONS[:5])
    provider = FakeProvider(incomplete, incomplete)

    prd = await generate_prd(LeadRequirements(), _client(provider))

    assert prd == incomplete
    assert len(provider.calls) == 2
    assert 'missing section "Users"' not in provider.calls[1]["messages"][-1]["content"]
    assert 'missing section "Proposed stack"' in provider.calls[1]["messages"][-1]["content"]


def test_filler_words_are_a_problem() -> None:
    problems = structural_problems(_prd() + "\nA seamless, robust system leveraging AI.")

    assert problems == ["remove these filler words: leveraging, robust, seamless"]
