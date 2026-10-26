"""Pipeline nodes.

Each node takes the state, does one thing, and returns a partial update. The
model writes prose and judgement; code owns anything that must be exact -- the
price arithmetic, the PRD's section structure, and the fit threshold.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from graph import mermaid, prompts, tools
from graph.llm import LLM, get_llm
from graph.schemas import (
    PRICE_LABEL,
    ClientNote,
    Decision,
    EffortEstimate,
    FitAssessment,
    LeadScore,
    LeadSignals,
    PRDContent,
    PriceNarrative,
    PriceRange,
    ReferralNote,
    Requirements,
    Signal,
)
from graph.state import PipelineState
from graph.tracing import observe, record_output

logger = logging.getLogger(__name__)

# Below this, the work is not in my wheelhouse and the run ends in a referral.
FIT_THRESHOLD = 0.5

_llm: LLM | None = None


def _model() -> LLM:
    global _llm
    if _llm is None:
        _llm = get_llm()
    return _llm


def set_llm(llm: LLM | None) -> None:
    """Override the model (tests, evals). ``None`` restores selection from settings."""
    global _llm
    _llm = llm


# --- nodes ----------------------------------------------------------------


def extract_requirements(state: PipelineState) -> dict[str, Any]:
    """Transcript -> problem, scope in/out, functional + non-functional reqs."""
    transcript = state["transcript"]

    with observe("extract_requirements", input={"chars": len(transcript)}) as span:
        requirements = _model().structured(
            prompt_name="extract_requirements",
            user=f"Discovery call transcript:\n\n{transcript}",
            schema=Requirements,
            context={"transcript": transcript},
        )
        record_output(span, requirements.model_dump())

    return {"requirements": requirements}


def assess_fit(state: PipelineState) -> dict[str, Any]:
    """Score 0-1 against the AI/agents/backend wheelhouse, and set the decision."""
    requirements: Requirements = state["requirements"]
    transcript = state["transcript"]

    with observe("assess_fit") as span:
        # Portfolio precedents are evidence for the score; stubbed for now.
        precedents = tools.portfolio_search(requirements.problem)

        fit: FitAssessment = _model().structured(
            prompt_name="assess_fit",
            user=(
                f"Requirements:\n{_dump(requirements)}\n\n"
                f"Closest prior work:\n{_dump(precedents)}\n\n"
                f"Transcript:\n{transcript}"
            ),
            schema=FitAssessment,
            context={"transcript": transcript, "requirements": requirements},
        )

        decision = Decision(
            status="proceed" if fit.fit_score >= FIT_THRESHOLD else "declined",
            fit_score=fit.fit_score,
            rationale=fit.rationale,
            concerns=fit.concerns,
            referral_hint=fit.referral_hint,
        )
        record_output(span, {"fit_score": fit.fit_score, "status": decision.status})

    # Only keys declared on PipelineState -- LangGraph rejects anything else.
    # ``fit_assessment`` travels on so ``score_lead`` can reuse the exact
    # assessment the routing decision was made on, rather than scoring fit a
    # second time and producing two numbers that disagree.
    return {
        "fit_score": fit.fit_score,
        "fit_assessment": fit,
        "decision": decision,
    }


def score_lead(state: PipelineState) -> dict[str, Any]:
    """Score budget and urgency, and assemble the three-axis lead score.

    Fit is not re-scored: it comes straight off the assessment that gated the
    run. This node only judges the two commercial axes, which nothing upstream
    looks at -- the pipeline proceeds on fit alone, and deliberately so. A
    well-funded project outside the wheelhouse is still a referral.

    Never raises. The score is triage information for a human, so losing it
    must not cost the proposal that carries the actual work.
    """
    requirements: Requirements = state["requirements"]
    transcript = state["transcript"]
    fit: FitAssessment | None = state.get("fit_assessment")

    with observe("score_lead") as span:
        try:
            signals: LeadSignals = _model().structured(
                prompt_name="score_lead",
                user=(
                    f"Requirements:\n{_dump(requirements)}\n\n"
                    f"Transcript:\n{transcript}"
                ),
                schema=LeadSignals,
                context={"transcript": transcript, "requirements": requirements},
            )
        except Exception as exc:
            # An unknown score is already a first-class outcome here, so a
            # failed call degrades into exactly that rather than into nothing.
            logger.exception("score_lead failed; falling back to unknown")
            unknown = Signal(
                score=None,
                rationale=f"Scoring failed ({type(exc).__name__}); not assessed.",
            )
            signals = LeadSignals(budget=unknown, urgency=unknown)

        score = LeadScore(
            fit=Signal(
                score=fit.fit_score if fit else state.get("fit_score"),
                rationale=fit.rationale if fit else "",
                evidence=list(fit.signals) if fit else [],
            ),
            budget=signals.budget,
            urgency=signals.urgency,
        )
        record_output(span, {
            "fit": score.fit.score,
            "budget": score.budget.score,
            "urgency": score.urgency.score,
            "priority": score.priority,
        })

    return {"lead_score": score}


def estimate_effort(state: PipelineState) -> dict[str, Any]:
    """Rough working days, as a band per workstream."""
    requirements: Requirements = state["requirements"]

    with observe("estimate_effort") as span:
        effort: EffortEstimate = _model().structured(
            prompt_name="estimate_effort",
            user=f"Requirements:\n{_dump(requirements)}",
            schema=EffortEstimate,
            context={"requirements": requirements},
        )
        effort = _ensure_bands(effort)
        record_output(
            span,
            {"low_days": effort.low_days, "high_days": effort.high_days,
             "confidence": effort.confidence},
        )

    return {"effort_estimate": effort}


def price(state: PipelineState) -> dict[str, Any]:
    """A range, never a firm number.

    The numbers are computed from effort x rate card; the model only supplies the
    justification. That is what makes the "never a firm number" rule structural
    rather than a thing the prompt has to keep remembering.
    """
    effort: EffortEstimate = state["effort_estimate"]
    requirements: Requirements = state["requirements"]

    with observe("price") as span:
        rates = tools.portfolio_rate_card()

        low = effort.low_days * rates["day_rate_low"]
        high = effort.high_days * rates["day_rate_high"] * (1 + rates["contingency"])
        low = max(low, rates["minimum_engagement"])
        high = max(high, low * 1.25)  # a band, always

        narrative: PriceNarrative = _model().structured(
            prompt_name="price",
            user=(
                f"Effort estimate:\n{_dump(effort)}\n\n"
                f"Requirements:\n{_dump(requirements)}"
            ),
            schema=PriceNarrative,
            context={"effort_estimate": effort, "requirements": requirements},
        )

        price_range = PriceRange(
            currency=rates["currency"],
            low=_round_to(low, 500),
            high=_round_to(high, 500),
            label=PRICE_LABEL,
            day_rate_low=rates["day_rate_low"],
            day_rate_high=rates["day_rate_high"],
            basis=narrative.basis,
            assumptions=narrative.assumptions,
            what_would_move_it=narrative.what_would_move_it,
        )
        record_output(span, price_range.model_dump())

    return {"price_range": price_range}


def draft_prd(state: PipelineState) -> dict[str, Any]:
    """Write the PRD. Model supplies content; code renders the structure."""
    requirements: Requirements = state["requirements"]
    effort: EffortEstimate = state["effort_estimate"]
    price_range: PriceRange = state["price_range"]

    with observe("draft_prd") as span:
        precedents = tools.portfolio_search(
            requirements.problem + " " + " ".join(requirements.scope_in)
        )

        content: PRDContent = _model().structured(
            prompt_name="draft_prd",
            user=(
                f"Requirements:\n{_dump(requirements)}\n\n"
                f"Effort:\n{_dump(effort)}\n\n"
                f"Prior work to draw on:\n{_dump(precedents)}"
            ),
            schema=PRDContent,
            context={
                "requirements": requirements,
                "effort_estimate": effort,
                "precedents": precedents,
            },
        )

        document = render_prd(requirements, content, price_range, effort)
        record_output(span, {"chars": len(document)})

    decision: Decision = state["decision"]
    return {"prd": document, "decision": decision}


def draft_client_note(state: PipelineState) -> dict[str, Any]:
    """Write the short note the lead gets after the call.

    Drafted here, in the pipeline, rather than at send time. Two reasons: it is
    stored alongside the proposal, so an operator can read what went out (or is
    about to), and the delivery sweep that retries a lost note does not need a
    model call to do it.

    The model writes three fields; the greeting, the turnaround line and the
    sign-off are rendered by the sender. Nothing here can put a price in front
    of a lead, because nothing here is given one.

    Never raises. This is the courtesy email -- a failure must not cost the
    proposal, and no note at all is better than a broken one.
    """
    requirements: Requirements = state["requirements"]
    transcript = state["transcript"]

    with observe("draft_client_note") as span:
        try:
            note: ClientNote = _model().structured(
                prompt_name="client_note",
                user=(
                    f"Requirements understood from the call:\n{_dump(requirements)}\n\n"
                    f"Transcript:\n{transcript}"
                ),
                schema=ClientNote,
                context={"transcript": transcript, "requirements": requirements},
            )
        except Exception:
            logger.exception("draft_client_note failed; the lead gets no note")
            return {}

        record_output(span, {"bullets": len(note.recap)})

    return {"client_note": note}


def decline_referral(state: PipelineState) -> dict[str, Any]:
    """Polite pass. Terminal branch -- no PRD, no price."""
    requirements: Requirements = state["requirements"]
    decision: Decision = state["decision"]

    with observe("decline_referral") as span:
        note: ReferralNote = _model().structured(
            prompt_name="decline_referral",
            user=(
                f"Requirements:\n{_dump(requirements)}\n\n"
                f"Why this is a pass:\n{_dump(decision)}"
            ),
            schema=ReferralNote,
            context={"requirements": requirements, "decision": decision},
        )
        record_output(span, {"chars": len(note.referral_note)})

    return {
        "decision": decision.model_copy(update={"referral_note": note.referral_note})
    }


# --- routing --------------------------------------------------------------


def route_on_fit(state: PipelineState) -> str:
    """The one conditional edge: below threshold, decline and stop."""
    return "decline_referral" if state["fit_score"] < FIT_THRESHOLD else "score_lead"


# --- rendering ------------------------------------------------------------

PRD_SECTIONS = [
    "Clarified problem",
    "Scope -- in",
    "Scope -- out",
    "Requirements",
    "Proposed architecture",
    "Assumptions",
    "Open questions",
    "Milestones",
    "Price range",
    "Risks",
]


def render_prd(
    requirements: Requirements,
    content: PRDContent,
    price_range: PriceRange,
    effort: EffortEstimate,
) -> str:
    """Assemble the PRD markdown.

    Section headings are fixed here rather than left to the model, so the eval
    checklist tests the content -- not whether the model remembered a heading.
    """
    out: list[str] = ["# Scoped PRD", ""]

    def section(title: str) -> None:
        out.extend([f"## {title}", ""])

    def bullets(items: list[str], empty: str = "_None recorded._") -> None:
        out.extend([f"- {i}" for i in items] if items else [empty])
        out.append("")

    section(PRD_SECTIONS[0])
    out.extend([content.clarified_problem, ""])

    section(PRD_SECTIONS[1])
    bullets(requirements.scope_in)

    section(PRD_SECTIONS[2])
    bullets(requirements.scope_out, "_Nothing was explicitly excluded on the call._")

    section(PRD_SECTIONS[3])
    out.extend(["### Functional", ""])
    bullets(requirements.functional)
    out.extend(["### Non-functional", ""])
    bullets(requirements.non_functional)

    section(PRD_SECTIONS[4])
    out.extend([content.architecture, ""])

    # The diagram goes after the prose, not instead of it: a reader whose
    # client renders no mermaid still gets the whole architecture in words.
    # A diagram that did not survive validation is simply absent -- see
    # graph.mermaid for why a broken fence is worse than no picture.
    diagram = mermaid.clean(content.architecture_diagram, where="prd")
    if diagram:
        out.extend([mermaid.fence(diagram), ""])

    section(PRD_SECTIONS[5])
    bullets(content.assumptions)

    section(PRD_SECTIONS[6])
    bullets(content.open_questions, "_None outstanding._")

    section(PRD_SECTIONS[7])
    if content.milestones:
        out.extend(["| Milestone | Deliverable | Days |", "| --- | --- | --- |"])
        out.extend(
            f"| {m.name} | {m.deliverable} | {m.days:g} |" for m in content.milestones
        )
    else:
        out.append("_Not yet sequenced._")
    out.append("")

    section(PRD_SECTIONS[8])
    out.extend([
        price_range.render(),
        "",
        f"Based on {effort.low_days:g}-{effort.high_days:g} working days "
        f"({effort.confidence} confidence) at "
        f"{price_range.currency} {price_range.day_rate_low:,}-"
        f"{price_range.day_rate_high:,} per day.",
        "",
        price_range.basis,
        "",
        "**Holds if:**",
    ])
    bullets(price_range.assumptions)
    out.append("**What moves it:**")
    bullets(price_range.what_would_move_it)

    section(PRD_SECTIONS[9])
    if content.risks:
        out.extend(["| Risk | Impact | Mitigation |", "| --- | --- | --- |"])
        out.extend(
            f"| {r.risk} | {r.impact} | {r.mitigation} |" for r in content.risks
        )
    else:
        out.append("_None identified._")
    out.append("")

    return "\n".join(out).rstrip() + "\n"


# --- helpers --------------------------------------------------------------


def _dump(value: Any) -> str:
    import json

    from pydantic import BaseModel

    if isinstance(value, BaseModel):
        value = value.model_dump()
    return json.dumps(value, indent=2, default=str)


def _ensure_bands(effort: EffortEstimate) -> EffortEstimate:
    """A workstream sized to the day is a workstream nobody thought about."""
    fixed = [
        w.model_copy(update={"high_days": round(w.low_days * 1.4, 1)})
        if w.high_days <= w.low_days
        else w
        for w in effort.breakdown
    ]
    return effort.model_copy(update={"breakdown": fixed})


def _round_to(value: float, step: int) -> int:
    return int(math.ceil(value / step) * step)
