"""LeadRequirements: the contract between every part of the system (SPEC section 7).

Do not change it without updating the extractor, PRD generator, evals and SPEC.md.
"""

from typing import Literal

from pydantic import BaseModel, EmailStr, Field


class Feature(BaseModel):
    name: str
    description: str
    priority: Literal["must", "should", "could"]


class LeadRequirements(BaseModel):
    # Contact
    name: str | None = None
    email: EmailStr | None = None
    company: str | None = None
    role: str | None = None

    # Problem
    problem_summary: str | None = Field(None, description="1-3 sentences, in the client's terms")
    current_workflow: str | None = Field(
        None, description="How they do it today, and what's slow/costly"
    )
    target_users: str | None = None

    # Scope
    features: list[Feature] = []
    integrations: list[str] = Field([], description="Existing tools/systems to connect to")

    # Constraints
    budget_range: Literal["<1k", "1k-5k", "5k-15k", "15k-50k", "50k+", "unknown"] = "unknown"
    timeline: str | None = None

    # Meta
    open_questions: list[str] = Field(
        [], description="Things Muhammad must clarify on the follow-up call"
    )
    lead_quality: Literal["hot", "warm", "cold"] | None = None
    lead_quality_reason: str | None = None


# The agent must try to collect these. `features` counts as collected with at least one entry.
REQUIRED_FIELDS: tuple[str, ...] = (
    "name",
    "email",
    "problem_summary",
    "current_workflow",
    "budget_range",
    "timeline",
    "features",
)
