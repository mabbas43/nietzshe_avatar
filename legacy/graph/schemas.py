"""Structured payloads produced by each node.

These are the schemas handed to the model for structured output, so the field
docstrings double as part of the prompt -- keep them terse and accurate.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

# The band is never a quote. Rendered verbatim wherever a price appears.
PRICE_LABEL = "estimate, final on my review"


class Requirements(BaseModel):
    problem: str
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    functional: list[str] = Field(default_factory=list)
    non_functional: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)


class FitAssessment(BaseModel):
    fit_score: float = Field(ge=0.0, le=1.0)
    rationale: str
    signals: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    referral_hint: str | None = None


class Signal(BaseModel):
    """One axis of the lead score.

    ``score`` is ``None`` when the interview never established it, and that is
    a different fact from a low score. Flattening "they were never asked about
    budget" into 0.0 reads as "they have no money" -- a confident guess about
    the one subject where being wrong costs the most. The operator needs to see
    the difference, so "unknown" survives all the way to the email.
    """

    score: float | None = Field(
        default=None,
        description="0.0-1.0, or null if the interview never established it. "
                    "Do not guess: null is a useful answer here.",
    )
    rationale: str = Field(description="One or two sentences. Why this score.")
    evidence: list[str] = Field(
        default_factory=list,
        description="What in the transcript supports it. Quote where you can.",
    )

    @field_validator("score")
    @classmethod
    def _clamp(cls, value: float | None) -> float | None:
        """Clamp rather than reject.

        A model that returns 1.2 has still expressed "as high as it goes", and
        losing the whole assessment to a validation error over the second
        decimal place helps nobody.
        """
        return None if value is None else min(1.0, max(0.0, float(value)))

    @property
    def band(self) -> str:
        """The score as a word. Code owns the thresholds, not the prompt."""
        if self.score is None:
            return "unknown"
        if self.score >= 0.67:
            return "high"
        if self.score >= 0.34:
            return "medium"
        return "low"

    def render(self) -> str:
        """``0.82 (high)`` / ``unknown``. Used in the operator's email."""
        return "unknown" if self.score is None else f"{self.score:.2f} ({self.band})"


class LeadSignals(BaseModel):
    """What the model judges about the *commercial* shape of the lead.

    Fit is not here on purpose: it is scored upstream by ``assess_fit``, where
    it gates the whole run. Asking a second call to re-score it would produce
    two numbers that disagree, and nothing would say which one the decision
    was actually made on.
    """

    budget: Signal
    urgency: Signal


class LeadScore(BaseModel):
    """The three numbers an operator triages on: fit, budget, urgency.

    Assembled by code from two model calls -- ``fit`` from the fit assessment
    that gated the pipeline, ``budget`` and ``urgency`` from the scoring node
    -- so the fit shown here is always the fit the decision was made on.
    """

    fit: Signal
    budget: Signal
    urgency: Signal

    @property
    def known(self) -> list[tuple[str, Signal]]:
        return [(n, s) for n, s in self.all if s.score is not None]

    @property
    def all(self) -> list[tuple[str, Signal]]:
        return [("fit", self.fit), ("budget", self.budget), ("urgency", self.urgency)]

    @property
    def priority(self) -> float | None:
        """A single number for sorting a queue. ``None`` if nothing is known.

        The mean of whatever was actually established, unweighted. A weighted
        blend would be inventing a business rule the operator never stated;
        the three numbers are right there for anyone who wants to weigh them
        differently.
        """
        scored = [s.score for _, s in self.known]
        return round(sum(scored) / len(scored), 2) if scored else None


class ClientNote(BaseModel):
    """The short note the lead gets after the call.

    The model writes only the parts that have to sound like a person who was
    listening. The greeting, the turnaround line and the sign-off are rendered
    by code -- that is what makes "no price ever reaches the lead unreviewed"
    a property of the system rather than a rule the prompt has to remember.
    """

    opening: str = Field(
        description="One sentence: thank them and name what you discussed. "
                    "No pleasantries beyond the one sentence."
    )
    recap: list[str] = Field(
        default_factory=list,
        description="Three to five short bullets: what you understood. Their "
                    "words where possible. Only what they actually said.",
    )
    correction_invite: str = Field(
        description="One sentence inviting them to correct anything you got "
                    "wrong. No questions that need an answer before you proceed."
    )


class Workstream(BaseModel):
    name: str
    low_days: float
    high_days: float
    note: str = ""


class EffortEstimate(BaseModel):
    breakdown: list[Workstream] = Field(default_factory=list)
    drivers: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"

    @property
    def low_days(self) -> float:
        return round(sum(w.low_days for w in self.breakdown), 1)

    @property
    def high_days(self) -> float:
        return round(sum(w.high_days for w in self.breakdown), 1)


class PriceNarrative(BaseModel):
    """The model writes the justification; code owns the numbers."""

    basis: str
    assumptions: list[str] = Field(default_factory=list)
    what_would_move_it: list[str] = Field(default_factory=list)


class PriceRange(BaseModel):
    currency: str = "USD"
    low: int
    high: int
    label: str = PRICE_LABEL
    day_rate_low: int = 0
    day_rate_high: int = 0
    basis: str = ""
    assumptions: list[str] = Field(default_factory=list)
    what_would_move_it: list[str] = Field(default_factory=list)

    def render(self) -> str:
        return (
            f"**{self.currency} {self.low:,} - {self.high:,}** "
            f"({self.label})"
        )


class ArtifactDoc(BaseModel):
    """One document of the ten-document client pack.

    The model writes the body; the title and the running order come from
    :data:`graph.pack.PACK`, so a pack is always the same ten documents in the
    same order whoever the lead is.
    """

    summary: str = Field(description="One sentence: what this document settles.")
    markdown: str = Field(description="The document body, in Markdown, without a top-level heading.")
    unknowns: list[str] = Field(
        default_factory=list,
        description="What this document could not settle and still needs an answer.",
    )


class Milestone(BaseModel):
    name: str
    deliverable: str
    days: float


class Risk(BaseModel):
    risk: str
    impact: str
    mitigation: str


class PRDContent(BaseModel):
    """The written sections. Document structure is rendered by code."""

    clarified_problem: str
    architecture: str
    architecture_diagram: str = Field(
        default="",
        description=(
            "A Mermaid flowchart of the proposed system: bare source starting "
            "`flowchart TD`, with no code fence around it. Every node must be "
            "something the evidence actually mentions -- a system they named, a "
            "component we are proposing. Fewer than 15 nodes. Leave empty if "
            "the interview did not establish enough to draw one honestly."
        ),
    )
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    milestones: list[Milestone] = Field(default_factory=list)
    risks: list[Risk] = Field(default_factory=list)


class ReferralNote(BaseModel):
    referral_note: str


class Decision(BaseModel):
    status: Literal["proceed", "declined"]
    fit_score: float
    rationale: str
    concerns: list[str] = Field(default_factory=list)
    referral_hint: str | None = None
    referral_note: str | None = None
