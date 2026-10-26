"""The seam between the live call and the brain.

The voice interview runs on the OpenAI Realtime model and captures its own
transcript as it is spoken. Nothing here touches LangGraph or MCP while the call
is in progress -- this module only runs once the call has ended.

Flow:

    call ends -> record_interview()    (fast, synchronous, as the socket closes)
              -> process_interview()   (background: pipeline -> DB -> alert -> pack)
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.transcript import extract_transcript, format_transcript
from db.base import SessionLocal, advisory_lock
from db.models import Interview, Proposal
from graph import run as run_pipeline
from graph.tools import notify_send_handoff

logger = logging.getLogger(__name__)


class DuplicateInterview(Exception):
    """This conversation was already recorded. Redelivery, not a new call."""

    def __init__(self, interview_id: Any, status: str) -> None:
        super().__init__(f"interview {interview_id} already recorded ({status})")
        self.interview_id = interview_id
        self.status = status


def record_interview(
    session: Session,
    *,
    conversation_id: str,
    payload: dict[str, Any],
) -> Interview:
    """Persist the transcript. Runs as the call's socket closes, so keep it quick.

    A call booked through ``POST /voice/session`` already has a row, in status
    ``created``, waiting for exactly this -- so the row is filled in rather than
    rejected. Only a conversation that has already moved past ``created`` is a
    genuine second attempt, and those raise :class:`DuplicateInterview` so the
    pipeline cannot run twice over one call.

    A transcript for a conversation we never booked (``evals.replay``) inserts a
    new row with no lead attached.
    """
    turns = extract_transcript(payload)
    transcript = format_transcript(turns)
    status = "received" if transcript else "failed"
    error = None if transcript else "the call produced no usable transcript"

    interview = session.scalar(
        select(Interview).where(Interview.conversation_id == conversation_id)
    )

    if interview is not None:
        if interview.status != "created":
            raise DuplicateInterview(interview.id, interview.status)
        # The room we opened has finished. Fill in what the call produced.
        interview.transcript = transcript or None
        interview.raw_payload = payload
        interview.status = status
        interview.error = error
        known = True
    else:
        interview = Interview(
            conversation_id=conversation_id,
            transcript=transcript or None,
            raw_payload=payload,
            status=status,
            error=error,
        )
        session.add(interview)
        known = False

    session.commit()
    session.refresh(interview)

    logger.info(
        "recorded interview %s (conversation=%s, %s, lead=%s, %d turns, %d chars)",
        interview.id, conversation_id,
        "opened by us" if known else "unknown to us",
        interview.lead_id, len(turns), len(transcript),
    )
    return interview


def process_interview(interview_id: Any) -> None:
    """Background task: run the pipeline, store the result, alert the operator.

    Opens its own session -- the request's session is long gone by the time this
    runs. Never raises; a failure is recorded on the interview row instead.
    """
    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        if interview is None:
            logger.error("interview %s vanished before processing", interview_id)
            return
        if not interview.transcript:
            logger.warning("interview %s has no transcript, skipping", interview_id)
            return

        interview.status = "processing"
        session.commit()

        try:
            result = run_pipeline(
                interview.transcript,
                metadata={
                    "conversation_id": interview.conversation_id,
                    "interview_id": str(interview.id),
                },
            )
        except Exception:
            logger.exception("pipeline failed for interview %s", interview_id)
            interview.status = "failed"
            interview.error = "pipeline raised; see logs"
            interview.processed_at = _now()
            session.commit()
            return

        proposal = _store_result(session, interview, result)
        _alert(session, interview, proposal)

    finally:
        session.close()

    # The lead's own note, before the pack. It is one small message and they
    # have been waiting since they hung up, whereas the pack is ten model calls
    # nobody is holding the line for. Its own session, and it never raises --
    # the proposal is committed either way.
    _send_client_note(interview_id)

    # The pack is ten more model calls and nobody is waiting on it -- the
    # operator already has the proposal and the alert. Deliberately outside the
    # try/finally above so it runs on its own session, and after the row a
    # human might already be reading.
    _write_pack(interview_id, proposal_decision=_decision_of(result))


def _decision_of(result: dict) -> str:
    decision = result.get("decision")
    return decision.status if decision else "pending"


def _send_client_note(interview_id: Any) -> None:
    """Mail the lead the short note drafted from their call.

    Every reason not to send -- a declined lead, an unproven address, the
    feature switched off -- lives in :mod:`app.services.client_note`, which
    returns them rather than raising. Nothing is decided here.
    """
    from app.services.client_note import send_quietly

    send_quietly(interview_id)


def _write_pack(interview_id: Any, *, proposal_decision: str) -> None:
    """Write the client pack, unless the pipeline declined the work.

    A declined lead gets a referral note, not ten documents about a system
    nobody is going to build.
    """
    if proposal_decision != "proceed":
        logger.info("pack: interview %s was %s, no pack", interview_id, proposal_decision)
        return

    from app.services.packs import generate_quietly

    generate_quietly(interview_id)


# Namespaced so it cannot collide with another advisory lock in the database.
RECOVERY_LOCK_KEY = 0x6474615F726376  # "dta_rcv"


def _recovery_lock(session: Session):
    """The pipeline sweep's advisory lock. See :func:`db.base.advisory_lock`."""
    return advisory_lock(session, RECOVERY_LOCK_KEY)


def recover_and_process(limit: int = 25) -> list[Any]:
    """Find interviews whose pipeline run never finished, and run them.

    ``process_interview`` runs in-process. A crash or a redeploy between the
    call ending and the end of the run leaves the row in ``processing`` (or
    ``received``, if the task never started) with no proposal attached. Nobody
    re-delivers a finished call, and the lead is not going to hold it again, so
    without this pass the interview is lost for good.

    The advisory lock is held across both the sweep and the runs, so a second
    worker cannot pick up a row this one has reset but not yet processed.
    Returns the ids actually processed.
    """
    session = SessionLocal()
    try:
        with _recovery_lock(session) as acquired:
            if not acquired:
                logger.info("recovery already running elsewhere; skipping")
                return []

            stalled = session.scalars(
                select(Interview)
                .where(
                    Interview.status.in_(("received", "processing")),
                    Interview.transcript.is_not(None),
                    ~Interview.id.in_(select(Proposal.interview_id)),
                )
                .order_by(Interview.created_at)
                .limit(limit)
            ).all()

            ids = []
            for interview in stalled:
                interview.status = "received"
                interview.error = None
                ids.append(interview.id)

            if not ids:
                return []

            session.commit()
            logger.warning(
                "recovering %d stalled interview(s): %s",
                len(ids), ", ".join(str(i) for i in ids),
            )

            for interview_id in ids:
                # Sequential on purpose: recovery should not stampede the
                # model API, and each run is billable.
                try:
                    process_interview(interview_id)
                except Exception:
                    logger.exception("recovery run failed for interview %s", interview_id)

            return ids
    finally:
        session.close()


def find_stalled(session: Session) -> list[Any]:
    """Interviews with a transcript but no proposal -- work that fell on the floor."""
    return list(
        session.scalars(
            select(Interview.id)
            .where(
                Interview.transcript.is_not(None),
                ~Interview.id.in_(select(Proposal.interview_id)),
            )
            .order_by(Interview.created_at)
        ).all()
    )


def reset_for_reprocess(session: Session, interview: Interview) -> None:
    """Clear a finished run so the pipeline can be re-run over the transcript.

    Drops any existing proposal -- a second run replaces the first rather than
    accumulating alternatives, which keeps the one-to-one with ``interviews``
    that the schema enforces anyway.
    """
    if interview.proposal is not None:
        session.delete(interview.proposal)
    interview.status = "received"
    interview.error = None
    interview.processed_at = None
    session.commit()


def _store_result(session: Session, interview: Interview, result: dict) -> Proposal:
    decision = result.get("decision")
    price = result.get("price_range")
    effort = result.get("effort_estimate")
    score = result.get("lead_score")
    note = result.get("client_note")

    proposal = Proposal(
        interview_id=interview.id,
        prd=result.get("prd"),
        fit_score=result.get("fit_score"),
        effort_low_days=effort.low_days if effort else None,
        effort_high_days=effort.high_days if effort else None,
        currency=price.currency if price else None,
        price_low=price.low if price else None,
        price_high=price.high if price else None,
        decision=decision.status if decision else "pending",
        rationale=decision.rationale if decision else None,
        referral_note=decision.referral_note if decision else None,
        # Both are absent on the decline branch, which never runs either node.
        # The two floats are denormalised out of the JSON so the operator queue
        # can sort on them without unpacking a blob per row.
        budget_score=score.budget.score if score else None,
        urgency_score=score.urgency.score if score else None,
        lead_score=score.model_dump() if score else None,
        client_note=note.model_dump() if note else None,
    )
    session.add(proposal)

    interview.status = "complete" if (decision and decision.status == "proceed") else "declined"
    interview.processed_at = _now()
    session.commit()
    session.refresh(proposal)

    logger.info(
        "interview %s -> %s (fit=%s, price=%s-%s)",
        interview.id, proposal.decision, proposal.fit_score,
        proposal.price_low, proposal.price_high,
    )
    return proposal


def _alert(session: Session, interview: Interview, proposal: Proposal) -> None:
    """Hand the approve/reject package to the operator.

    Stubbed via the notify MCP server's stand-in; a failure here must not lose
    the proposal, which is already committed.
    """
    summary = _summarise(interview, proposal)
    try:
        # Stand-in for the notify MCP server until it is wired over MCP.
        notify_send_handoff(lead_id=interview.conversation_id, summary=summary)
        proposal.alerted_at = _now()
        session.commit()
        logger.info("ALERT -> operator\n%s", summary)
    except Exception:
        logger.exception("alert failed for interview %s (proposal is saved)", interview.id)


def _summarise(interview: Interview, proposal: Proposal) -> str:
    lines = [
        f"Interview {interview.conversation_id} -> {proposal.decision.upper()}",
        f"Fit score: {proposal.fit_score}",
    ]
    # "—" rather than 0: the interview simply never reached money or timing,
    # and a zero here would read as "no budget, no hurry".
    if proposal.lead_score:
        lines.append(
            f"Budget: {_axis(proposal.budget_score)}  "
            f"Urgency: {_axis(proposal.urgency_score)}"
        )
    if proposal.decision == "proceed":
        lines += [
            f"Effort: {proposal.effort_low_days}-{proposal.effort_high_days} days",
            f"Price: {proposal.currency} {proposal.price_low:,}-{proposal.price_high:,} "
            "(estimate, final on my review)",
            "",
            "Awaiting your approve/reject.",
        ]
    else:
        lines += ["", "Declined -- referral note drafted, not yet sent."]
    return "\n".join(lines)


def _axis(score: float | None) -> str:
    """One lead-score axis for the alert. Never invents a number."""
    return "—" if score is None else f"{score:.2f}"


def _now() -> datetime:
    return datetime.now(timezone.utc)
