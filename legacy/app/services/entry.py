"""The entry gate.

Decides what kind of call a visitor gets, and makes sure an unpaid one can never
cost more than the taster allowance.

Enforcement is server-side in three layers:

1. **The clock is ours.** The cap is counted down in
   ``app/services/voice.py``, on this server, and the socket is closed when it
   runs out. The browser is told the cap but is not trusted with it. This is the
   layer that actually stops the meter.
2. **Idle calls die fast.** A taster gets short absent and left timeouts, so an
   abandoned call shuts down in seconds rather than sitting open.
3. **Quota.** One lead gets ``TASTER_MAX_PER_LEAD`` taster calls, ever. Without
   this, the cap is just a per-call limit and a tire-kicker can reopen forever.

The tier is derived from the database, never from the request body.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from db.models import Interview, Lead

logger = logging.getLogger(__name__)

TASTER = "taster"
FULL = "full"


class GateError(Exception):
    """The visitor is not entitled to the call they asked for."""

    def __init__(self, message: str, *, code: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class TierPolicy:
    """Resolved limits for one call."""

    def __init__(self, tier: str, settings: Settings) -> None:
        self.tier = tier
        if tier == TASTER:
            self.max_seconds = settings.taster_max_seconds
            self.absent_timeout = settings.taster_absent_timeout
            self.left_timeout = settings.taster_left_timeout
        else:
            self.max_seconds = settings.full_max_seconds
            self.absent_timeout = settings.full_absent_timeout
            self.left_timeout = settings.full_left_timeout

    def as_dict(self) -> dict[str, int]:
        return {
            "max_call_duration": self.max_seconds,
            "participant_absent_timeout": self.absent_timeout,
            "participant_left_timeout": self.left_timeout,
        }


def normalise_email(email: str | None) -> str | None:
    return email.strip().lower() or None if email and email.strip() else None


def get_or_create_lead(
    session: Session,
    *,
    email: str | None,
    name: str | None = None,
    company: str | None = None,
) -> Lead:
    """Find or create the lead for an email address.

    An email is required. Without one every booking would mint a fresh ``Lead``
    with a null email -- and Postgres permits any number of nulls in a unique
    column -- so each request would arrive with an untouched taster quota and
    the free-minute cap would be worth nothing.

    Note this identifies rather than authenticates: the address is not verified,
    so the quota binds to a claimed address. Rate limiting is what keeps that
    from being trivially farmed; see ``app/services/ratelimit.py``.
    """
    email = normalise_email(email)
    if not email:
        raise GateError(
            "An email address is required to book a call.",
            code="email_required",
            status_code=400,
        )

    lead = session.scalar(select(Lead).where(Lead.email == email))

    if lead is None:
        lead = Lead(email=email, name=name, company=company, status="new")
        session.add(lead)
        session.commit()
        session.refresh(lead)
        logger.info("created lead %s (%s)", lead.id, email)
    elif name and not lead.name:
        lead.name = name
        lead.company = lead.company or company
        session.commit()

    return lead


def taster_calls_used(session: Session, lead: Lead) -> int:
    """Every taster room ever opened for this lead.

    Counts bookings, not completed calls: the taster is free, so a room that
    was opened and abandoned has to cost the allowance something or the cap is
    just a per-call limit.
    """
    return int(
        session.scalar(
            select(func.count())
            .select_from(Interview)
            .where(Interview.lead_id == lead.id, Interview.tier == TASTER)
        )
        or 0
    )


def full_calls_used(session: Session, lead: Lead) -> int:
    """Full interviews this lead has actually held.

    Unlike the taster, a booked-but-never-connected room does not count. A
    ``created`` row is one where the socket never opened -- a refused
    microphone, a closed tab -- and someone who has paid should be able to try
    again rather than losing the interview to a browser prompt. Nothing is
    spent until a call is finalised, which is when the row leaves ``created``.
    """
    return int(
        session.scalar(
            select(func.count())
            .select_from(Interview)
            .where(
                Interview.lead_id == lead.id,
                Interview.tier == FULL,
                Interview.status != "created",
            )
        )
        or 0
    )


def is_verified(lead: Lead) -> bool:
    return lead.email_verified_at is not None


def mark_verified(session: Session, lead: Lead) -> Lead:
    """Record that this address was proven. Idempotent."""
    if lead.email_verified_at is None:
        lead.email_verified_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(lead)
        logger.info("lead %s verified their address", lead.id)
    return lead


def resolve_policy(
    session: Session,
    lead: Lead,
    settings: Settings,
    *,
    requested_tier: str | None = None,
) -> TierPolicy:
    """Decide the tier. Paid state comes from the database, never the request.

    A paid lead gets full calls until the payment is spent. An unpaid lead gets
    a taster until the quota is gone, then nothing -- refusing is the whole
    point of the gate.
    """
    if lead.is_paid:
        used = full_calls_used(session, lead)
        if used >= settings.full_max_per_lead:
            # Without this a payment is a subscription: `is_paid` is never
            # cleared, so one fee bought unlimited 45-minute calls forever.
            raise GateError(
                f"This interview has already been held ({used}/"
                f"{settings.full_max_per_lead}). Get in touch to arrange another.",
                code="full_exhausted",
                status_code=409,
            )
        return TierPolicy(FULL, settings)

    if requested_tier == FULL:
        raise GateError(
            "This lead has not paid for a full interview.",
            code="payment_required",
            status_code=402,
        )

    used = taster_calls_used(session, lead)
    if used >= settings.taster_max_per_lead:
        raise GateError(
            f"The free taster has already been used ({used}/{settings.taster_max_per_lead}). "
            "Book the full interview to continue.",
            code="taster_exhausted",
            status_code=402,
        )

    return TierPolicy(TASTER, settings)


def record_conversation(
    session: Session,
    *,
    lead: Lead,
    policy: TierPolicy,
    conversation_id: str,
    conversation_url: str,
    channel: str = "voice",
) -> Interview:
    """Persist the call at booking time, so the quota has something to count."""
    interview = Interview(
        lead_id=lead.id,
        conversation_id=conversation_id,
        channel=channel,
        tier=policy.tier,
        max_duration_seconds=policy.max_seconds,
        conversation_url=conversation_url,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=policy.max_seconds),
        status="created",
    )
    session.add(interview)
    session.commit()
    session.refresh(interview)

    logger.info(
        "booked %s %s call %s for lead %s (cap %ds)",
        policy.tier, channel, conversation_id, lead.id, policy.max_seconds,
    )
    return interview


def mark_paid(
    session: Session,
    *,
    lead: Lead,
    transaction_id: str | None,
    customer_id: str | None,
    amount_cents: int | None,
    currency: str | None,
) -> Lead:
    """Idempotent -- Paddle redelivers, and both success events can arrive."""
    if lead.is_paid:
        logger.info("lead %s already marked paid, ignoring", lead.id)
        return lead

    lead.is_paid = True
    lead.paid_at = datetime.now(timezone.utc)
    lead.status = "paid"
    lead.paddle_transaction_id = transaction_id or lead.paddle_transaction_id
    lead.paddle_customer_id = customer_id or lead.paddle_customer_id
    lead.amount_paid_cents = amount_cents
    lead.currency = currency
    session.commit()
    session.refresh(lead)

    logger.info("lead %s marked PAID (%s %s)", lead.id, amount_cents, currency)
    return lead
