"""The operator's side of the handoff.

The pipeline writes a proposal and sends an alert; until now nothing could read
one back, so the approve/reject the whole system exists to produce had nowhere
to happen. These endpoints are that surface.

Every route needs ``OPERATOR_TOKEN`` as a bearer token. They expose each lead's
transcript, PRD and price band, so with no token configured the routes refuse
rather than defaulting to open.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.services.interviews import find_stalled, process_interview, reset_for_reprocess
from app.services.packs import (
    find_packless,
    generate_for_interview,
    pack_state,
    read_pack,
    recover_packs,
)
from app.services import pack_render
from app.services import client_note
from app.services.delivery import DeliveryError, deliver_pack, deliver_quietly
from db.base import get_session
from db.models import Artifact, Interview, Lead, Proposal
from graph.pack import BY_SLUG, PACK

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/operator", tags=["operator"])

APPROVED = "approved"
REJECTED = "rejected"
PENDING = "pending"


def require_operator(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    """Bearer-token gate.

    A constant-time compare, because this token is the only thing between the
    internet and every lead's commercial detail.
    """
    import hmac

    if not settings.operator_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OPERATOR_TOKEN is not configured; operator routes are disabled",
        )

    scheme, _, presented = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="expected an 'Authorization: Bearer <token>' header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hmac.compare_digest(presented.strip(), settings.operator_token):
        logger.warning("rejected operator request: bad token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid operator token"
        )


# --- reading --------------------------------------------------------------


class ProposalSummary(BaseModel):
    proposal_id: uuid.UUID
    interview_id: uuid.UUID
    conversation_id: str
    lead_email: str | None
    lead_company: str | None
    decision: str
    operator_decision: str
    fit_score: float | None
    currency: str | None
    price_low: int | None
    price_high: int | None
    effort_low_days: float | None
    effort_high_days: float | None
    created_at: datetime
    decided_at: datetime | None

    # Whether the ten documents actually landed. On the summary because "the
    # pack never got written" is otherwise invisible until someone opens the
    # page and finds a 404.
    pack_documents: int = 0
    pack_failed: int = 0
    pack_complete: bool = False

    # And whether it reached an inbox. A pack that was written but never sent
    # looks identical to a delivered one from the queue, which is exactly the
    # failure this is here to make visible.
    pack_emailed_at: datetime | None = None
    pack_email_error: str | None = None

    # The other two axes beside fit. Null means the interview never established
    # it, which is a different fact from a low score -- do not render a null as
    # a zero in any client of this API.
    budget_score: float | None = None
    urgency_score: float | None = None

    # Whether the lead has heard anything. Null with no error means "not yet",
    # and the sweep reads it the same way.
    client_emailed_at: datetime | None = None
    client_email_error: str | None = None


class ProposalDetail(ProposalSummary):
    prd: str | None
    rationale: str | None
    referral_note: str | None
    operator_note: str | None
    transcript: str | None

    # The full score, with the rationale and quoted evidence behind each axis.
    lead_score: dict | None = None
    # What was drafted for the lead -- worth reading before pressing send, and
    # the only record of what they were told afterwards.
    client_note: dict | None = None


class ProposalPage(BaseModel):
    total: int
    returned: int
    proposals: list[ProposalSummary]


def _summary(
    proposal: Proposal,
    interview: Interview,
    lead: Lead | None,
    *,
    pack_documents: int = 0,
    pack_failed: int = 0,
) -> dict:
    return {
        "pack_documents": pack_documents,
        "pack_failed": pack_failed,
        "pack_complete": (
            pack_documents == len(PACK) and not pack_failed
            if proposal.decision == "proceed"
            # A declined lead is not missing a pack; it is correctly without one.
            else True
        ),
        "pack_emailed_at": interview.pack_emailed_at,
        "pack_email_error": interview.pack_email_error,
        "budget_score": proposal.budget_score,
        "urgency_score": proposal.urgency_score,
        "client_emailed_at": interview.client_emailed_at,
        "client_email_error": interview.client_email_error,
        "proposal_id": proposal.id,
        "interview_id": interview.id,
        "conversation_id": interview.conversation_id,
        "lead_email": lead.email if lead else None,
        "lead_company": lead.company if lead else None,
        "decision": proposal.decision,
        "operator_decision": proposal.operator_decision,
        "fit_score": proposal.fit_score,
        "currency": proposal.currency,
        "price_low": proposal.price_low,
        "price_high": proposal.price_high,
        "effort_low_days": proposal.effort_low_days,
        "effort_high_days": proposal.effort_high_days,
        "created_at": proposal.created_at,
        "decided_at": proposal.decided_at,
    }


def _pack_counts() -> tuple:
    """Rows written and rows that errored, per interview, as scalar subqueries.

    Correlated rather than joined so the queue keeps returning one row per
    proposal whether or not a pack exists.
    """
    written = (
        select(func.count())
        .select_from(Artifact)
        .where(Artifact.interview_id == Interview.id)
        .correlate(Interview)
        .scalar_subquery()
    )
    failed = (
        select(func.count())
        .select_from(Artifact)
        .where(Artifact.interview_id == Interview.id, Artifact.error.is_not(None))
        .correlate(Interview)
        .scalar_subquery()
    )
    return written, failed


@router.get(
    "/proposals", response_model=ProposalPage, dependencies=[Depends(require_operator)]
)
def list_proposals(
    operator_decision: str | None = Query(
        default=None, description="Filter: pending | approved | rejected"
    ),
    decision: str | None = Query(default=None, description="Filter: proceed | declined"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> ProposalPage:
    """The review queue. Newest first, pending ones are what need attention."""
    written, failed = _pack_counts()
    query = (
        select(Proposal, Interview, Lead, written, failed)
        .join(Interview, Proposal.interview_id == Interview.id)
        .outerjoin(Lead, Interview.lead_id == Lead.id)
    )
    count_query = select(func.count()).select_from(Proposal)

    if operator_decision:
        query = query.where(Proposal.operator_decision == operator_decision)
        count_query = count_query.where(Proposal.operator_decision == operator_decision)
    if decision:
        query = query.where(Proposal.decision == decision)
        count_query = count_query.where(Proposal.decision == decision)

    total = session.scalar(count_query) or 0
    rows = session.execute(
        query.order_by(Proposal.created_at.desc()).limit(limit).offset(offset)
    ).all()

    return ProposalPage(
        total=total,
        returned=len(rows),
        proposals=[
            ProposalSummary(
                **_summary(p, i, l, pack_documents=written, pack_failed=failed)
            )
            for p, i, l, written, failed in rows
        ],
    )


@router.get(
    "/proposals/{proposal_id}",
    response_model=ProposalDetail,
    dependencies=[Depends(require_operator)],
)
def get_proposal(
    proposal_id: uuid.UUID, session: Session = Depends(get_session)
) -> ProposalDetail:
    """One proposal in full: the PRD, the rationale, and the transcript behind it."""
    written, failed = _pack_counts()
    row = session.execute(
        select(Proposal, Interview, Lead, written, failed)
        .join(Interview, Proposal.interview_id == Interview.id)
        .outerjoin(Lead, Interview.lead_id == Lead.id)
        .where(Proposal.id == proposal_id)
    ).first()

    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown proposal")

    proposal, interview, lead, pack_written, pack_failed = row
    return ProposalDetail(
        **_summary(
            proposal, interview, lead,
            pack_documents=pack_written, pack_failed=pack_failed,
        ),
        prd=proposal.prd,
        rationale=proposal.rationale,
        referral_note=proposal.referral_note,
        operator_note=proposal.operator_note,
        transcript=interview.transcript,
        lead_score=proposal.lead_score,
        client_note=proposal.client_note,
    )


# --- deciding -------------------------------------------------------------


class DecisionRequest(BaseModel):
    decision: str = Field(description="approved | rejected | pending")
    note: str | None = Field(default=None, description="Why. Kept with the proposal.")


class DecisionResponse(BaseModel):
    proposal_id: uuid.UUID
    operator_decision: str
    decided_at: datetime | None


@router.post(
    "/proposals/{proposal_id}/decision",
    response_model=DecisionResponse,
    dependencies=[Depends(require_operator)],
)
def decide(
    proposal_id: uuid.UUID,
    body: DecisionRequest,
    session: Session = Depends(get_session),
) -> DecisionResponse:
    """Approve or reject. Reversible -- set it back to ``pending`` to undo."""
    choice = body.decision.strip().lower()
    if choice not in {APPROVED, REJECTED, PENDING}:
        raise HTTPException(
            status_code=422,
            detail=f"decision must be one of: {APPROVED}, {REJECTED}, {PENDING}",
        )

    proposal = session.get(Proposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown proposal")

    proposal.operator_decision = choice
    proposal.operator_note = body.note or proposal.operator_note
    proposal.decided_at = None if choice == PENDING else datetime.now(timezone.utc)
    session.commit()

    logger.info("operator marked proposal %s as %s", proposal_id, choice)
    return DecisionResponse(
        proposal_id=proposal.id,
        operator_decision=proposal.operator_decision,
        decided_at=proposal.decided_at,
    )


# --- recovery -------------------------------------------------------------


class ReprocessResponse(BaseModel):
    interview_id: uuid.UUID
    status: str


@router.post(
    "/interviews/{interview_id}/reprocess",
    response_model=ReprocessResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_operator)],
)
def reprocess(
    interview_id: uuid.UUID,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> ReprocessResponse:
    """Re-run the pipeline over a stored transcript.

    The manual counterpart to the startup recovery sweep: for an interview that
    failed, or one worth re-running after a prompt edit. Any existing proposal
    is replaced.
    """
    interview = session.get(Interview, interview_id)
    if interview is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown interview")
    if not interview.transcript:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="interview has no transcript to reprocess",
        )

    reset_for_reprocess(session, interview)
    background.add_task(process_interview, interview.id)

    logger.info("operator requested reprocess of interview %s", interview_id)
    return ReprocessResponse(interview_id=interview.id, status="queued")


class StalledResponse(BaseModel):
    stalled: list[uuid.UUID]


@router.get(
    "/interviews/stalled",
    response_model=StalledResponse,
    dependencies=[Depends(require_operator)],
)
def stalled(session: Session = Depends(get_session)) -> StalledResponse:
    """Interviews with a transcript but no proposal -- work that fell on the floor."""
    return StalledResponse(stalled=find_stalled(session))


# --- the client pack ------------------------------------------------------


class PackDocument(BaseModel):
    number: int
    slug: str
    title: str
    summary: str | None = None
    body: str | None = None
    unknowns: list[str] = Field(default_factory=list)
    model: str | None = None
    error: str | None = None
    generated_at: datetime | None = None


class PackResponse(BaseModel):
    interview_id: str
    documents: list[PackDocument]
    """Everything the pack itself said it could not settle, in one list."""
    open_questions: list[str] = Field(default_factory=list)


def _pack_documents(rows: list[Artifact]) -> list[PackDocument]:
    return [
        PackDocument(
            number=row.number,
            slug=row.slug,
            title=row.title,
            summary=row.summary,
            body=row.body,
            unknowns=list(row.unknowns or []),
            model=row.model,
            error=row.error,
            generated_at=row.generated_at,
        )
        for row in rows
    ]


def _load_interview(session: Session, interview_id: uuid.UUID) -> Interview:
    interview = session.get(Interview, interview_id)
    if interview is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such interview")
    return interview


@router.get(
    "/interviews/{interview_id}/pack",
    response_model=PackResponse,
    dependencies=[Depends(require_operator)],
)
def get_pack(
    interview_id: uuid.UUID, session: Session = Depends(get_session)
) -> PackResponse:
    """The ten documents written from this interview."""
    _load_interview(session, interview_id)
    rows = read_pack(session, interview_id)
    return PackResponse(
        interview_id=str(interview_id),
        documents=_pack_documents(rows),
        open_questions=[u for row in rows for u in (row.unknowns or [])],
    )


@router.get(
    "/interviews/{interview_id}/pack.html",
    response_class=HTMLResponse,
    dependencies=[Depends(require_operator)],
)
def get_pack_page(
    interview_id: uuid.UUID, session: Session = Depends(get_session)
) -> HTMLResponse:
    """The same pack as one page: what the lead would be sent, once approved."""
    interview = _load_interview(session, interview_id)
    rows = read_pack(session, interview_id)
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="no pack for this interview yet; POST .../pack/regenerate to write one",
        )
    proposal = session.scalar(
        select(Proposal).where(Proposal.interview_id == interview_id)
    )
    return HTMLResponse(
        pack_render.render(
            interview=interview,
            lead=interview.lead,
            proposal=proposal,
            documents=rows,
        )
    )


class RegenerateRequest(BaseModel):
    slugs: list[str] | None = Field(
        default=None,
        description="Regenerate only these documents. Omit for all ten.",
    )


class RegenerateResponse(BaseModel):
    interview_id: str
    queued: bool
    documents: list[str]


@router.post(
    "/interviews/{interview_id}/pack/regenerate",
    response_model=RegenerateResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_operator)],
)
def regenerate_pack(
    interview_id: uuid.UUID,
    background: BackgroundTasks,
    body: RegenerateRequest | None = None,
    session: Session = Depends(get_session),
) -> RegenerateResponse:
    """Rewrite the pack, or named documents in it.

    Each document is a model call, so this answers 202 and does the writing in
    the background -- the same shape as reprocessing an interview.
    """
    interview = _load_interview(session, interview_id)
    if not interview.transcript:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="this interview has no transcript to write from",
        )

    slugs = (body.slugs if body else None) or None
    if slugs:
        unknown = [slug for slug in slugs if slug not in BY_SLUG]
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "unknown_document",
                    "message": f"no such document: {', '.join(unknown)}",
                    "documents": [spec.slug for spec in PACK],
                },
            )

    background.add_task(_regenerate, interview_id, slugs)
    return RegenerateResponse(
        interview_id=str(interview_id),
        queued=True,
        documents=slugs or [spec.slug for spec in PACK],
    )


def _regenerate(interview_id: uuid.UUID, slugs: list[str] | None) -> None:
    """Background task. Never raises past the log."""
    try:
        generate_for_interview(interview_id, only=slugs)
    except Exception:
        logger.exception("pack regeneration failed for interview %s", interview_id)
        return

    # Not forced: a pack that already reached the operator is not re-sent for a
    # regeneration they asked for and are watching. This is here for the other
    # case -- a pack whose first delivery failed, now repaired and worth a
    # second attempt. POST .../pack/send forces one.
    deliver_quietly(interview_id)


# --- sending the pack -----------------------------------------------------


class SendPackResponse(BaseModel):
    interview_id: str
    sent: bool
    to: str | None = None
    attachments: list[str] = Field(default_factory=list)
    """Why it was not sent. Null when it was."""
    reason: str | None = None


@router.post(
    "/interviews/{interview_id}/pack/send",
    response_model=SendPackResponse,
    dependencies=[Depends(require_operator)],
)
def send_pack(
    interview_id: uuid.UUID,
    force: bool = False,
    session: Session = Depends(get_session),
) -> SendPackResponse:
    """Mail the pack to the operator now.

    Synchronous, unlike regeneration: this is one SMTP round-trip, and the
    answer an operator wants is whether it actually went -- which a 202 could
    not tell them. ``force=true`` re-sends one that already did.
    """
    _load_interview(session, interview_id)
    try:
        result = deliver_pack(interview_id, force=force)
    except DeliveryError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    return SendPackResponse(
        interview_id=str(interview_id),
        sent=result.sent,
        to=result.to,
        attachments=result.attachments,
        reason=result.reason,
    )


class SendClientNoteResponse(BaseModel):
    interview_id: str
    sent: bool
    """Where it went. Null when nothing was sent."""
    to: str | None = None
    """Why it was not sent. Null when it was."""
    reason: str | None = None


@router.post(
    "/interviews/{interview_id}/client-note/send",
    response_model=SendClientNoteResponse,
    dependencies=[Depends(require_operator)],
)
def send_client_note(
    interview_id: uuid.UUID,
    force: bool = False,
    session: Session = Depends(get_session),
) -> SendClientNoteResponse:
    """Mail the lead the note drafted from their call.

    Synchronous for the same reason as the pack: the answer wanted is whether
    it went. ``force=true`` re-sends one that already did, for a note lost in
    transit -- it does not override any of the other gates, so a declined lead
    or an unproven address still comes back unsent with a reason.

    Note that this sends to the *lead*, not to you. ``reason`` is always worth
    reading before assuming a quiet response meant success.
    """
    _load_interview(session, interview_id)
    try:
        result = client_note.send_note(interview_id, force=force)
    except client_note.ClientNoteError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    return SendClientNoteResponse(
        interview_id=str(interview_id),
        sent=result.sent,
        to=result.to,
        reason=result.reason,
    )


# --- packs that never landed ---------------------------------------------


class PackStateResponse(BaseModel):
    interview_id: uuid.UUID
    written: int
    failed: int
    missing: list[str]
    complete: bool


class MissingPacksResponse(BaseModel):
    expected: int
    interviews: list[PackStateResponse]


@router.get(
    "/packs/missing",
    response_model=MissingPacksResponse,
    dependencies=[Depends(require_operator)],
)
def missing_packs(
    limit: int = Query(default=25, ge=1, le=200),
    session: Session = Depends(get_session),
) -> MissingPacksResponse:
    """Interviews that should have ten documents and do not.

    The pack's counterpart to ``/interviews/stalled``. A pack is written last,
    after the operator has already been alerted, so nobody is waiting on it and
    nobody notices when it silently fails -- this is where that shows up.
    """
    states = [pack_state(session, i) for i in find_packless(session, limit=limit)]
    return MissingPacksResponse(
        expected=len(PACK),
        interviews=[
            PackStateResponse(
                interview_id=state.interview_id,
                written=state.written,
                failed=state.failed,
                missing=state.missing,
                complete=state.complete,
            )
            for state in states
        ],
    )


class RecoverPacksResponse(BaseModel):
    queued: bool
    interviews: list[uuid.UUID]


@router.post(
    "/packs/recover",
    response_model=RecoverPacksResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_operator)],
)
def recover_missing_packs(
    background: BackgroundTasks,
    limit: int = Query(default=10, ge=1, le=100),
    session: Session = Depends(get_session),
) -> RecoverPacksResponse:
    """Write the packs that never landed. The manual form of the startup sweep.

    Answers with what it is about to attempt and does the writing in the
    background: each interview here is up to ten model calls.
    """
    pending = find_packless(session, limit=limit)
    background.add_task(_recover_packs, limit)
    logger.info("operator requested pack recovery (%d interview(s) pending)", len(pending))
    return RecoverPacksResponse(queued=True, interviews=pending)


def _recover_packs(limit: int) -> None:
    """Background task. Never raises past the log."""
    try:
        recover_packs(limit=limit)
    except Exception:
        logger.exception("pack recovery sweep failed")
