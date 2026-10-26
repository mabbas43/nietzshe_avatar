import pytest
from pydantic import ValidationError

from app.schemas.requirements import REQUIRED_FIELDS, LeadRequirements


def test_defaults_mean_nothing_was_said() -> None:
    lead = LeadRequirements()

    assert lead.name is None
    assert lead.email is None
    assert lead.features == []
    assert lead.budget_range == "unknown"
    assert lead.lead_quality is None


def test_rejects_invalid_email_and_budget() -> None:
    with pytest.raises(ValidationError):
        LeadRequirements(email="not-an-email")
    with pytest.raises(ValidationError):
        LeadRequirements.model_validate({"budget_range": "about 10k"})


def test_required_fields_exist_on_schema() -> None:
    assert set(REQUIRED_FIELDS) <= set(LeadRequirements.model_fields)
