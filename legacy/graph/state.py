"""Pipeline state."""

from __future__ import annotations

from typing import TypedDict

from graph.schemas import (
    ClientNote,
    Decision,
    EffortEstimate,
    FitAssessment,
    LeadScore,
    PriceRange,
    Requirements,
)


class PipelineState(TypedDict, total=False):
    """Interview transcript in, scoped PRD + price range out.

    ``total=False`` because nodes return partial updates and the decline branch
    never populates the pricing or PRD keys.
    """

    transcript: str
    requirements: Requirements
    fit_score: float
    # The assessment behind ``fit_score``, kept so the lead score can show the
    # same number the routing decision was made on rather than a second opinion.
    fit_assessment: FitAssessment
    lead_score: LeadScore
    effort_estimate: EffortEstimate
    price_range: PriceRange
    prd: str
    # The short note for the lead. Absent on the decline branch, and absent if
    # drafting it failed -- both mean "send nothing".
    client_note: ClientNote
    decision: Decision
