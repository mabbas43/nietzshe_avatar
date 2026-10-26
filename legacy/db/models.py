"""Postgres models.

``sqlalchemy.Uuid`` rather than the postgresql-specific ``UUID`` so the same
models load under SQLite for a quick local run; on Postgres it still renders as
a native ``uuid`` column.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from db.base import Base

# JSONB on Postgres, plain JSON elsewhere.
JSONType = JSON().with_variant(JSONB(), "postgresql")


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    name: Mapped[str | None] = mapped_column(String(200))
    company: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(50), default="new")

    # When this address was last proven to belong to whoever is asking, by
    # clicking a link sent to it. Null means the address is merely *claimed* --
    # which is all a typed-in email ever is. Required to claim a stored
    # entitlement; not required for the free taster.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- payment gate ---
    is_paid: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    amount_paid_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(8))
    paddle_customer_id: Mapped[str | None] = mapped_column(String(120))
    paddle_transaction_id: Mapped[str | None] = mapped_column(String(200), index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    interviews: Mapped[list[Interview]] = relationship(back_populates="lead")


class Interview(Base):
    """One interview: a voice call on the OpenAI Realtime model.

    ``lead_id`` is nullable because a transcript can be recorded for a
    conversation nobody booked through us -- a replayed fixture, say.
    """

    __tablename__ = "interviews"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("leads.id"))

    # Our id for this conversation ("voice_<hex>"). Unique, so one call can
    # never be recorded -- and so never processed -- twice.
    conversation_id: Mapped[str] = mapped_column(String(200), unique=True)

    # How the lead talked to us. Only "voice" is produced now; older rows may
    # still say "video", from when there was a second channel.
    channel: Mapped[str] = mapped_column(
        String(20), default="voice", server_default="voice", index=True
    )

    transcript: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict | None] = mapped_column(JSONType)

    # --- entry gate ---
    # taster = unpaid, hard-capped. full = paid.
    tier: Mapped[str] = mapped_column(String(20), default="full", index=True)
    max_duration_seconds: Mapped[int | None] = mapped_column(Integer)
    conversation_url: Mapped[str | None] = mapped_column(Text)
    # When the server's clock will have hard-stopped the call at the latest.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # created -> received -> processing -> complete | declined | failed
    status: Mapped[str] = mapped_column(String(50), default="received", index=True)
    error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- pack delivery ---
    # Set only when a sender that actually reaches an inbox accepted the
    # message. The console sender leaves this null on purpose: it logs the mail
    # rather than sending it, and a timestamp here would claim a delivery that
    # never happened. Null with no error means "not yet"; the recovery sweep
    # reads it that way and tries again.
    pack_emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pack_email_error: Mapped[str | None] = mapped_column(Text)

    # --- the lead's own note ---
    # The short "thanks, here's what I understood" sent to the lead after the
    # call. Tracked separately from the pack because it goes to a different
    # person for a different reason: the pack is the operator's to act on, this
    # is the client's to correct. Losing one must not suppress the other, and a
    # retry of one must not re-send the other.
    client_emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    client_email_error: Mapped[str | None] = mapped_column(Text)

    lead: Mapped[Lead | None] = relationship(back_populates="interviews")
    proposal: Mapped[Proposal | None] = relationship(
        back_populates="interview", uselist=False
    )
    artifacts: Mapped[list[Artifact]] = relationship(
        back_populates="interview",
        cascade="all, delete-orphan",
        order_by="Artifact.number",
    )


class Proposal(Base):
    """The approve/reject package produced by the pipeline."""

    __tablename__ = "proposals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interviews.id"), unique=True
    )

    prd: Mapped[str | None] = mapped_column(Text)
    fit_score: Mapped[float | None] = mapped_column(Float)
    effort_low_days: Mapped[float | None] = mapped_column(Float)
    effort_high_days: Mapped[float | None] = mapped_column(Float)

    # --- lead score ---
    # Two more axes alongside fit, for triaging a queue: can they pay, and when
    # do they need it. Null means the interview never established it, which is
    # a different fact from a low score and is kept distinguishable all the way
    # to the operator's inbox -- a guessed budget is the one number nobody can
    # tell was guessed.
    #
    # The floats are denormalised out of ``lead_score`` so the queue can sort
    # and filter without unpacking JSON on every row; ``lead_score`` holds the
    # whole thing, rationale and quoted evidence included.
    budget_score: Mapped[float | None] = mapped_column(Float)
    urgency_score: Mapped[float | None] = mapped_column(Float)
    lead_score: Mapped[dict | None] = mapped_column(JSONType)

    # The note drafted for the lead, as written by the pipeline and before the
    # sender wraps it in a greeting and a sign-off. Stored so an operator can
    # read what went out, and so re-sending a lost note costs no model call.
    client_note: Mapped[dict | None] = mapped_column(JSONType)

    currency: Mapped[str | None] = mapped_column(String(8))
    price_low: Mapped[int | None] = mapped_column(Integer)
    price_high: Mapped[int | None] = mapped_column(Integer)

    # What the pipeline concluded: proceed | declined.
    decision: Mapped[str] = mapped_column(String(50), default="pending", index=True)
    rationale: Mapped[str | None] = mapped_column(Text)
    referral_note: Mapped[str | None] = mapped_column(Text)

    # What the human concluded: pending | approved | rejected. Separate from
    # ``decision`` because the operator overriding the pipeline is the entire
    # point of the handoff -- collapsing them would lose what the model said.
    operator_decision: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    operator_note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    interview: Mapped[Interview] = relationship(back_populates="proposal")


class Artifact(Base):
    """One document of the client pack, written from one interview.

    Ten rows per interview, replaced wholesale on a regeneration rather than
    versioned -- the transcript is the source of truth, and a pack is cheap to
    write again.
    """

    __tablename__ = "artifacts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), index=True
    )

    # Position and identity come from graph.pack.PACK, so a pack is always the
    # same ten documents in the same order.
    number: Mapped[int] = mapped_column(Integer)
    slug: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(200))

    summary: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    unknowns: Mapped[list | None] = mapped_column(JSONType)

    model: Mapped[str | None] = mapped_column(String(120))
    error: Mapped[str | None] = mapped_column(Text)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    interview: Mapped[Interview] = relationship(back_populates="artifacts")


class CallClaim(Base):
    """Which process is currently running a given call.

    Replaces an in-process set. That set was correct with one worker and a lie
    with two: each process held its own, so one ticket opened one call per
    worker and both billed.

    Held for the length of a call, which is up to 45 minutes, so it cannot
    simply be taken and released -- a process that dies mid-call would keep the
    interview locked forever. Instead the holder refreshes ``heartbeat_at`` as
    it goes, and a claim whose heartbeat has stopped is considered abandoned and
    may be taken over. That makes a crash cost one heartbeat interval rather
    than the whole interview.

    One row per interview, deleted on a clean disconnect.
    """

    __tablename__ = "call_claims"

    interview_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), primary_key=True
    )
    # Which process holds it: "<host>:<pid>:<uuid4>". The random suffix matters
    # -- a recycled pid must not be able to refresh or release someone else's
    # claim.
    holder: Mapped[str] = mapped_column(String(120))

    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RateLimitWindow(Base):
    """One counter, for one caller, for one fixed window.

    Also replaces per-process state: with N workers the effective allowance was
    N times what was configured, and the endpoints behind it are the ones that
    cost money downstream.

    A fixed window rather than the sliding one it replaces. Sliding needs a row
    per request and a scan per check; fixed needs one row per caller per window
    and a single atomic increment. The cost is the usual edge case -- a caller
    can spend their whole allowance at the end of one window and again at the
    start of the next -- which for "how many billable calls may one IP start
    per hour" is not worth a table scan.
    """

    __tablename__ = "rate_limit_windows"

    # Which limit: "conversation", "checkout", "verify".
    bucket: Mapped[str] = mapped_column(String(40), primary_key=True)
    # The caller. An IP address today; long enough for an IPv6 address.
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Start of the window this row counts, floored to the window length.
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True
    )
    hits: Mapped[int] = mapped_column(Integer, default=1)


Index("ix_interviews_status_created", Interview.status, Interview.created_at)
Index("ix_artifacts_interview_slug", Artifact.interview_id, Artifact.slug, unique=True)
# Supports the sweep that clears counters for windows that have closed.
Index("ix_rate_limit_windows_window_start", RateLimitWindow.window_start)
