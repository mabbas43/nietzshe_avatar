"""LeadRequirements -> draft PRD markdown, using the doc model (SPEC section 10, PRD generator)."""

import logging
import re

from app.agent import prompts
from app.llm.client import ChatMessage, LLMClient, ModelRole, TokenBudget
from app.schemas.requirements import LeadRequirements

logger = logging.getLogger(__name__)

# The 10 sections every PRD must have, in order.
PRD_SECTIONS: tuple[str, ...] = (
    "Summary",
    "Problem & current workflow",
    "Users",
    "Features",
    "Proposed solution",
    "Proposed stack",
    "Architecture",
    "Rough phases",
    "Risks & assumptions",
    "Open questions",
)

_HEADING = re.compile(r"^#{1,3}\s+(?:\d+\.\s*)?(.+?)\s*$", re.MULTILINE)
_MERMAID_BLOCK = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)
_OUTER_FENCE = re.compile(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.DOTALL)
# Filler the prompt bans; the model slips them in anyway, so they trigger the retry.
_FILLER = re.compile(r"\b(seamless\w*|leverag\w*|robust\w*|cutting-edge)\b", re.IGNORECASE)


def _normalise_heading(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("&", "and")).strip().lower()


def missing_sections(markdown: str) -> list[str]:
    headings = [_normalise_heading(h) for h in _HEADING.findall(markdown)]
    return [
        section
        for section in PRD_SECTIONS
        if not any(h.startswith(_normalise_heading(section)) for h in headings)
    ]


def mermaid_blocks(markdown: str) -> list[str]:
    return [block.strip() for block in _MERMAID_BLOCK.findall(markdown)]


def structural_problems(markdown: str) -> list[str]:
    """Cheap checks we can fix with one retry. The real Mermaid parse lives in the evals."""
    problems = [f'missing section "{s}"' for s in missing_sections(markdown)]
    blocks = mermaid_blocks(markdown)
    if not blocks:
        problems.append("no ```mermaid block in the Architecture section")
    elif not all(b.startswith(("flowchart", "graph")) for b in blocks):
        problems.append('the Mermaid block must start with "flowchart LR"')
    if filler := sorted({w.lower() for w in _FILLER.findall(markdown)}):
        problems.append("remove these filler words: " + ", ".join(filler))
    return problems


def _strip_outer_fence(text: str) -> str:
    match = _OUTER_FENCE.match(text.strip())
    return match.group(1).strip() if match else text.strip()


async def generate_prd(
    requirements: LeadRequirements,
    llm: LLMClient,
    *,
    budget: TokenBudget | None = None,
) -> str:
    conversation: list[ChatMessage] = [
        {"role": "system", "content": prompts.PRD_SYSTEM},
        {
            "role": "user",
            "content": prompts.PRD_USER.format(
                requirements_json=requirements.model_dump_json(indent=2)
            ),
        },
    ]
    markdown = _strip_outer_fence(
        await llm.complete(ModelRole.DOC, conversation, budget=budget, temperature=0.3)
    )
    problems = structural_problems(markdown)
    if not problems:
        return markdown

    logger.warning("PRD has problems, retrying once: %s", problems)
    retry: list[ChatMessage] = [
        *conversation,
        {"role": "assistant", "content": markdown},
        {"role": "user", "content": prompts.PRD_RETRY.format(problems="\n".join(problems))},
    ]
    markdown = _strip_outer_fence(
        await llm.complete(ModelRole.DOC, retry, budget=budget, temperature=0.3)
    )
    if remaining := structural_problems(markdown):
        # Still worth sending: Muhammad can fix a missing section by hand.
        logger.warning("PRD still has problems after retry: %s", remaining)
    return markdown
