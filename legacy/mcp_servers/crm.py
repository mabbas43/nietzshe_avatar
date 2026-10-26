"""CRM MCP server -- leads, their payment state, and their interview history.

    uv run python -m mcp_servers.crm

Backed by the same Postgres the API writes to, so this reflects real state
rather than a parallel copy.
"""

from __future__ import annotations

import uuid

from fastmcp import FastMCP
from sqlalchemy import select

from db.base import SessionLocal
from db.models import Interview, Lead, Proposal

mcp = FastMCP("crm")


def _lead_payload(lead: Lead) -> dict:
    return {
        "lead_id": str(lead.id),
        "email": lead.email,
        "name": lead.name,
        "company": lead.company,
        "status": lead.status,
        "is_paid": lead.is_paid,
        "paid_at": lead.paid_at.isoformat() if lead.paid_at else None,
        "amount_paid_cents": lead.amount_paid_cents,
        "currency": lead.currency,
        "created_at": lead.created_at.isoformat() if lead.created_at else None,
    }


@mcp.tool
def get_lead(lead_id: str) -> dict:
    """Fetch one lead by id, or by email if the id is not a UUID."""
    session = SessionLocal()
    try:
        lead = None
        try:
            lead = session.get(Lead, uuid.UUID(str(lead_id)))
        except (ValueError, AttributeError):
            pass
        if lead is None:
            lead = session.scalar(
                select(Lead).where(Lead.email == str(lead_id).strip().lower())
            )
        if lead is None:
            return {"found": False, "lead_id": lead_id}
        return {"found": True, **_lead_payload(lead)}
    finally:
        session.close()


@mcp.tool
def list_leads(paid_only: bool = False, limit: int = 50) -> list[dict]:
    """Recent leads, newest first."""
    session = SessionLocal()
    try:
        query = select(Lead).order_by(Lead.created_at.desc()).limit(limit)
        if paid_only:
            query = query.where(Lead.is_paid.is_(True))
        return [_lead_payload(lead) for lead in session.scalars(query)]
    finally:
        session.close()


@mcp.tool
def get_lead_history(lead_id: str) -> dict:
    """Every interview a lead has had, and the proposal each produced."""
    session = SessionLocal()
    try:
        try:
            key = uuid.UUID(str(lead_id))
        except (ValueError, AttributeError):
            return {"found": False, "lead_id": lead_id}

        lead = session.get(Lead, key)
        if lead is None:
            return {"found": False, "lead_id": lead_id}

        interviews = session.scalars(
            select(Interview)
            .where(Interview.lead_id == lead.id)
            .order_by(Interview.created_at)
        ).all()

        history = []
        for interview in interviews:
            proposal = session.scalar(
                select(Proposal).where(Proposal.interview_id == interview.id)
            )
            history.append({
                "interview_id": str(interview.id),
                "conversation_id": interview.conversation_id,
                "tier": interview.tier,
                "status": interview.status,
                "created_at": interview.created_at.isoformat() if interview.created_at else None,
                "proposal": None if proposal is None else {
                    "decision": proposal.decision,
                    "operator_decision": proposal.operator_decision,
                    "fit_score": proposal.fit_score,
                    "price_low": proposal.price_low,
                    "price_high": proposal.price_high,
                    "currency": proposal.currency,
                },
            })

        return {"found": True, **_lead_payload(lead), "interviews": history}
    finally:
        session.close()


if __name__ == "__main__":
    mcp.run()
