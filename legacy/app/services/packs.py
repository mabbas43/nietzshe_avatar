"""The client pack: generate, store, read back.

The seam between :mod:`graph.pack` (which writes ten documents) and the
database (which keeps them). Runs after the proposal is stored and the operator
alerted, so a slow pack never delays the thing a human is waiting for, and a
failed pack never costs anyone the proposal.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from db.base import SessionLocal, advisory_lock
from db.models import Artifact, Interview, Proposal
from graph import pack as packs
from graph.schemas import PriceRange

logger = logging.getLogger(__name__)


class PackError(RuntimeError):
    """The pack could not be generated at all."""


def generate_for_interview(
    interview_id: Any,
    *,
    only: list[str] | None = None,
    retries: int | None = None,
    settings: Settings | None = None,
) -> list[Artifact]:
    """Write (or rewrite) the pack for one interview. Opens its own session.

    ``only`` regenerates a subset by slug -- one document that came back thin
    does not need the other nine written again.

    A document whose model call failed is tried again before the pack is
    stored, ``retries`` times (default ``PACK_RETRIES``). Most failures here are
    a rate limit or a dropped connection rather than anything about the
    evidence, and a second attempt a moment later usually lands -- which is
    cheaper than an operator noticing the gap and asking for a regeneration.
    """
    settings = settings or get_settings()
    retries = settings.pack_retries if retries is None else retries
    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        if interview is None:
            raise PackError(f"interview {interview_id} does not exist")
        if not interview.transcript:
            raise PackError(f"interview {interview_id} has no transcript to write from")

        evidence = evidence_for(session, interview)
        logger.info(
            "pack: writing %d document(s) for interview %s (%d chars of evidence)",
            len(only or packs.PACK), interview.id, len(evidence),
        )

        documents = packs.build_pack(
            evidence, only=only, max_workers=settings.pack_max_concurrency
        )
        documents = _retry_failures(
            documents, evidence, retries=retries, settings=settings
        )
        stored = _store(session, interview, documents)

        failed = [d.spec.slug for d in documents if not d.ok]
        logger.info(
            "pack: interview %s -> %d document(s)%s",
            interview.id, len(stored),
            f", {len(failed)} failed: {', '.join(failed)}" if failed else "",
        )
        return stored
    finally:
        session.close()


def _retry_failures(
    documents: list[packs.GeneratedDoc],
    evidence: str,
    *,
    retries: int,
    settings: Settings,
) -> list[packs.GeneratedDoc]:
    """Write the failed documents again, in place, up to ``retries`` times."""
    for attempt in range(1, max(0, retries) + 1):
        failed = [doc.spec.slug for doc in documents if not doc.ok]
        if not failed:
            break

        logger.warning(
            "pack: retry %d/%d for %d document(s): %s",
            attempt, retries, len(failed), ", ".join(failed),
        )
        rewritten = {
            doc.spec.slug: doc
            for doc in packs.build_pack(
                evidence, only=failed, max_workers=settings.pack_max_concurrency
            )
        }
        documents = [
            doc if doc.ok else rewritten.get(doc.spec.slug, doc) for doc in documents
        ]

    return documents


def generate_quietly(interview_id: Any) -> None:
    """Background entry point: write the pack, then mail it.

    Never raises; the proposal already landed. Delivery is attempted only for a
    pack that came out whole -- a pack with a hole in it is the recovery
    sweep's problem, and spending the delivery on it would mean the operator's
    one copy is the broken one.
    """
    settings = get_settings()
    if not settings.pack_enabled:
        logger.info("pack: disabled, skipping interview %s", interview_id)
        return

    try:
        documents = generate_for_interview(interview_id, settings=settings)
    except Exception:
        logger.exception("pack: generation failed for interview %s", interview_id)
        return

    if any(doc.error for doc in documents):
        logger.warning(
            "pack: interview %s has failed document(s); leaving delivery to the "
            "recovery sweep, once the pack is whole",
            interview_id,
        )
        return

    from app.services.delivery import deliver_quietly

    deliver_quietly(interview_id)


def evidence_for(session: Session, interview: Interview) -> str:
    """Everything the pack is allowed to know about one interview.

    The interview agent's own record of *how* it knows each thing travels with
    the transcript, so the documents can carry the distinction between what the
    lead said and what the agent worked out.
    """
    proposal = session.scalar(
        select(Proposal).where(Proposal.interview_id == interview.id)
    )
    lead = interview.lead
    raw = interview.raw_payload or {}

    price = None
    if proposal and proposal.price_low is not None:
        price = PriceRange(
            currency=proposal.currency or "USD",
            low=proposal.price_low,
            high=proposal.price_high or proposal.price_low,
        )

    effort = None
    if proposal and proposal.effort_low_days is not None:
        effort = {
            "low_days": proposal.effort_low_days,
            "high_days": proposal.effort_high_days,
        }

    return packs.build_evidence(
        transcript=interview.transcript or "",
        fit_score=proposal.fit_score if proposal else None,
        effort=effort,
        price=price,
        prd=proposal.prd if proposal else None,
        discovery=raw.get("discovery"),
        lead={
            "name": lead.name if lead else None,
            "company": lead.company if lead else None,
            "email": lead.email if lead else None,
            "channel": interview.channel,
            "interview length": (
                f"{raw.get('duration_seconds')} seconds"
                if raw.get("duration_seconds") else None
            ),
            "how it ended": raw.get("ended"),
            "tier": interview.tier,
        },
    )


def _store(
    session: Session, interview: Interview, documents: list[packs.GeneratedDoc]
) -> list[Artifact]:
    """Replace the documents that were just written, keep the rest.

    A regeneration of one document must not orphan the other nine, so the
    delete is scoped to the slugs in hand.
    """
    slugs = [doc.spec.slug for doc in documents]
    session.execute(
        delete(Artifact).where(
            Artifact.interview_id == interview.id, Artifact.slug.in_(slugs)
        )
    )

    rows = [
        Artifact(
            interview_id=interview.id,
            number=doc.spec.number,
            slug=doc.spec.slug,
            title=doc.spec.title,
            summary=doc.summary,
            body=doc.markdown,
            unknowns=doc.unknowns,
            model=doc.model,
            error=doc.error,
        )
        for doc in documents
    ]
    session.add_all(rows)
    session.commit()
    for row in rows:
        session.refresh(row)
    return rows


def read_pack(session: Session, interview_id: Any) -> list[Artifact]:
    return list(
        session.scalars(
            select(Artifact)
            .where(Artifact.interview_id == interview_id)
            .order_by(Artifact.number)
        ).all()
    )


# --- is the pack actually there? -----------------------------------------


@dataclass(frozen=True)
class PackState:
    """What an interview's pack looks like on disk, against what it should be."""

    interview_id: Any
    written: int
    failed: int
    missing: list[str] = field(default_factory=list)

    @property
    def expected(self) -> int:
        return len(packs.PACK)

    @property
    def complete(self) -> bool:
        return self.written == self.expected and not self.failed and not self.missing


def pack_state(session: Session, interview_id: Any) -> PackState:
    """Count one interview's pack. Cheap enough for the operator queue."""
    rows = read_pack(session, interview_id)
    usable = {row.slug for row in rows if _usable(row)}
    return PackState(
        interview_id=interview_id,
        written=len(rows),
        failed=sum(1 for row in rows if row.error),
        missing=[spec.slug for spec in packs.PACK if spec.slug not in usable],
    )


def _usable(row: Artifact) -> bool:
    return not row.error and bool((row.body or "").strip())


def find_packless(session: Session, *, limit: int = 25) -> list[Any]:
    """Interviews that should have a full pack and do not.

    "Should" is the same condition ``_write_pack`` applies at the end of the
    pipeline: a transcript, and a proposal that said proceed. A declined lead is
    not missing a pack, it is correctly without one.

    Catches the whole family of ways ten documents fail to appear -- the
    process died mid-pack, ``PACK_ENABLED`` was off at the time, the model was
    down, or a document errored and nobody noticed -- because all of them look
    the same from here: fewer than ten usable rows.
    """
    counts = (
        select(
            Artifact.interview_id.label("interview_id"),
            func.count().label("rows"),
            func.count(Artifact.error).label("failed"),
        )
        .group_by(Artifact.interview_id)
        .subquery()
    )

    return list(
        session.scalars(
            select(Interview.id)
            .join(Proposal, Proposal.interview_id == Interview.id)
            .outerjoin(counts, counts.c.interview_id == Interview.id)
            .where(
                Proposal.decision == "proceed",
                Interview.transcript.is_not(None),
                or_(
                    counts.c.rows.is_(None),
                    counts.c.rows < len(packs.PACK),
                    counts.c.failed > 0,
                ),
            )
            .order_by(Interview.created_at)
            .limit(limit)
        ).all()
    )


# Namespaced so it cannot collide with the pipeline sweep's lock, which runs
# from the same startup thread a moment earlier.
PACK_RECOVERY_LOCK_KEY = 0x6474615F70636B  # "dta_pck"


def recover_packs(limit: int = 10) -> list[Any]:
    """Write the packs that never landed. Returns the interviews repaired.

    The counterpart to ``recover_and_process``: that one exists because a
    proposal can be lost to a crash, this one because the pack can. The pack is
    written last, in a daemon thread, minutes after the lead has gone -- which
    makes it the single most likely piece of an interview to go missing, and
    the only piece nothing was watching.

    Only the documents that are actually absent or broken are rewritten, so
    repairing one bad document out of ten costs one model call, not ten.
    """
    settings = get_settings()
    if not settings.pack_enabled:
        logger.info("pack: disabled, skipping recovery")
        return []

    session = SessionLocal()
    try:
        with advisory_lock(session, PACK_RECOVERY_LOCK_KEY) as acquired:
            if not acquired:
                logger.info("pack recovery already running elsewhere; skipping")
                return []

            ids = find_packless(session, limit=limit)
            if not ids:
                return []

            logger.warning(
                "pack: recovering %d interview(s) with an incomplete pack: %s",
                len(ids), ", ".join(str(i) for i in ids),
            )

            repaired: list[Any] = []
            for interview_id in ids:
                state = pack_state(session, interview_id)
                # Sequential on purpose: recovery should not stampede the model
                # API, and every document is billable.
                try:
                    generate_for_interview(
                        interview_id, only=state.missing or None, settings=settings
                    )
                    repaired.append(interview_id)
                except Exception:
                    logger.exception("pack: recovery failed for interview %s", interview_id)

            return repaired
    finally:
        session.close()
