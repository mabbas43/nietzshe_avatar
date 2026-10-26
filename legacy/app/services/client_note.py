"""The note the lead gets after their call.

Everything else in this system is written for the operator. This one piece of
mail goes to the client, and it is the only message that reaches a third party
without a human reading it first. That single fact sets every rule below.

What it says: thank you, here is what I understood, tell me if I got it wrong,
you will hear back within a stated period. That is all. A misunderstanding
caught the same day is free; the same misunderstanding found after the scope is
written costs a rewrite, and the lead has spent a week believing we were
building the wrong thing.

What it never says: a price, a scope commitment, a date, or anything about the
architecture. The pipeline drafts three fields -- an opening, a few recap
bullets, an invitation to correct -- and this module wraps them in a greeting,
one code-owned turnaround sentence, and a sign-off. The model is never handed
the price band, so "no unreviewed number reaches a lead" is a property of what
the note is made of rather than a rule a prompt has to keep remembering.

Who it will not mail:

* a lead we have no address for;
* an address that was merely typed in, unless ``CLIENT_EMAIL_REQUIRE_PROVEN_
  ADDRESS`` is off. A free taster needs only an email to start, so without this
  gate the taster is a way to make us send mail to a stranger;
* a lead the pipeline declined -- they get a referral note, written by a human,
  not a cheerful "I'll be in touch" about work that is not being taken.

Delivery is recorded on the interview, exactly as the pack's is and for the
same reason: a redeploy between drafting the note and sending it must not lose
it silently. A sender that only logs never sets the timestamp.
"""

from __future__ import annotations

import html as _html
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.services.delivery import Delivery
from app.services.email import EmailError, Sender, get_sender
from db.base import SessionLocal, advisory_lock
from db.models import Interview, Lead, Proposal
from graph.schemas import ClientNote

logger = logging.getLogger(__name__)


class ClientNoteError(RuntimeError):
    """The note could not be sent, and the caller asked for something impossible."""


# --- the public entry points ---------------------------------------------


def send_note(
    interview_id: Any,
    *,
    force: bool = False,
    settings: Settings | None = None,
    sender: Sender | None = None,
) -> Delivery:
    """Mail one lead the note drafted from their call. Opens its own session.

    Raises :class:`ClientNoteError` only for what a caller asked for and cannot
    have -- an interview that does not exist. Every other refusal comes back as
    an unsent :class:`Delivery` with the reason in it, because "we deliberately
    did not mail this lead" is a normal outcome here, not an error.

    ``force`` re-sends a note that already went out. The operator endpoint uses
    it for a note lost in transit; it will still refuse every other gate.
    """
    settings = settings or get_settings()

    if not settings.client_email_enabled:
        return Delivery(interview_id, False, reason="CLIENT_EMAIL_ENABLED is off")

    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        if interview is None:
            raise ClientNoteError(f"interview {interview_id} does not exist")

        refusal = _why_not(interview, interview.lead, interview.proposal, settings)
        if refusal:
            logger.info("client note: not sending for %s -- %s", interview_id, refusal)
            return Delivery(interview_id, False, reason=refusal)

        if interview.client_emailed_at and not force:
            return Delivery(
                interview_id, False, to=interview.lead.email,
                reason=f"already sent at {interview.client_emailed_at:%Y-%m-%d %H:%M} UTC",
            )

        lead = interview.lead
        note = ClientNote(**interview.proposal.client_note)
        message = compose(lead=lead, note=note, settings=settings)

        post = sender or get_sender()
        try:
            post.send(
                to=lead.email,
                subject=message.subject,
                body=message.body,
                html=message.html,
                reply_to=settings.client_email_reply_to or None,
            )
        except Exception as exc:
            interview.client_email_error = f"{type(exc).__name__}: {exc}"
            session.commit()
            logger.exception("client note failed for interview %s", interview_id)
            return Delivery(
                interview_id, False, to=lead.email, reason=interview.client_email_error,
            )

        # The console sender logged the note; it did not send it. Recording it
        # as sent would mean nobody ever retries a note the lead never got.
        if not post.delivers:
            interview.client_email_error = None
            session.commit()
            logger.warning(
                "client note for interview %s was logged, not sent -- "
                "EMAIL_SENDER=%s does not deliver.",
                interview_id, post.name,
            )
            return Delivery(
                interview_id, False, to=lead.email,
                reason=f"logged only: the {post.name} sender does not deliver mail",
            )

        interview.client_emailed_at = _now()
        interview.client_email_error = None
        session.commit()

        logger.info("client note for interview %s sent to %s", interview_id, lead.email)
        return Delivery(interview_id, True, to=lead.email)
    finally:
        session.close()


def send_quietly(interview_id: Any) -> Delivery | None:
    """Background entry point. Never raises; the proposal is already stored."""
    try:
        return send_note(interview_id)
    except Exception:
        logger.exception("client note failed for interview %s", interview_id)
        return None


def _why_not(
    interview: Interview,
    lead: Lead | None,
    proposal: Proposal | None,
    settings: Settings,
) -> str | None:
    """The reason this lead gets no note, or ``None`` if they should.

    Pure and ordered cheapest-first, so it can be called from the sweep's query
    path as well as the sender. Every branch returns something an operator can
    read in the queue -- a note that silently did not go out is the failure
    this whole function exists to prevent.
    """
    if proposal is None:
        return "the pipeline has not produced a proposal yet"
    if proposal.decision != "proceed":
        return (
            f"the pipeline {proposal.decision} this lead; a referral note is a "
            "human's to write and send"
        )
    if not proposal.client_note:
        return "no note was drafted for this interview"
    if lead is None:
        return "no lead is attached to this interview"
    if not lead.email:
        return "the lead has no email address"

    # A free taster needs only a typed-in address to start, which makes it a
    # way to have us mail someone who never asked to hear from us. Paying, or
    # clicking a link, is what turns a claimed address into a proven one.
    if settings.client_email_require_proven_address:
        proven = lead.email_verified_at is not None or interview.tier == "full"
        if not proven:
            return (
                f"the address is unverified and this was a {interview.tier} "
                "interview, so it was never proven to belong to them"
            )

    return None


# --- recovery -------------------------------------------------------------


def find_unsent(session: Session, *, limit: int = 25) -> list[Any]:
    """Interviews with a drafted note that was never sent.

    Filters in SQL only on what SQL can see -- a drafted note, a proceed
    decision, an address, nothing sent yet. The proven-address rule stays in
    :func:`_why_not` rather than being duplicated here as a second copy of the
    same policy that could drift from the first; the sender applies it, and a
    row that fails it is skipped with a reason.
    """
    return list(
        session.scalars(
            select(Interview.id)
            .join(Proposal, Proposal.interview_id == Interview.id)
            .join(Lead, Lead.id == Interview.lead_id)
            .where(
                Interview.client_emailed_at.is_(None),
                Proposal.decision == "proceed",
                Proposal.client_note.is_not(None),
                Lead.email.is_not(None),
            )
            .order_by(Interview.created_at)
            .limit(limit)
        ).all()
    )


# Namespaced so it cannot collide with the pipeline, pack or delivery sweeps,
# which run from the same startup thread moments earlier.
CLIENT_NOTE_LOCK_KEY = 0x6474615F636C6E  # "dta_cln"


def recover_notes(limit: int = 25) -> list[Any]:
    """Send the notes that were drafted but never sent. Returns those sent.

    The fourth startup sweep. Its window is the widest of the four: the note is
    drafted at the end of the pipeline and sent after the proposal is stored,
    so anything that interrupts the run between those two points leaves a lead
    who has been interviewed and then heard nothing at all.
    """
    settings = get_settings()
    if not settings.client_email_enabled:
        return []

    # A sender that only logs would make this sweep re-log every unsent note on
    # every boot, for ever, without ever clearing one.
    try:
        post = get_sender()
    except EmailError:
        logger.exception("client note recovery: no usable sender")
        return []
    if not post.delivers:
        logger.info(
            "client note recovery: EMAIL_SENDER=%s does not deliver, skipping",
            post.name,
        )
        return []

    session = SessionLocal()
    try:
        with advisory_lock(session, CLIENT_NOTE_LOCK_KEY) as acquired:
            if not acquired:
                logger.info("client note recovery already running elsewhere; skipping")
                return []

            ids = find_unsent(session, limit=limit)
            if not ids:
                return []

            logger.warning(
                "client note: %d note(s) drafted but never sent: %s",
                len(ids), ", ".join(str(i) for i in ids),
            )

            sent: list[Any] = []
            for interview_id in ids:
                try:
                    if send_note(interview_id, settings=settings, sender=post).sent:
                        sent.append(interview_id)
                except Exception:
                    logger.exception("client note recovery failed for %s", interview_id)

            return sent
    finally:
        session.close()


# --- composing ------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    """A composed note, before anything tries to send it.

    No attachments field, unlike the pack's: this message is prose and stays
    prose. A lead who is sent files before anyone has reviewed the scope has
    been sent the wrong thing.
    """

    subject: str
    body: str
    html: str


def compose(
    *,
    lead: Lead | None,
    note: ClientNote,
    settings: Settings | None = None,
) -> Message:
    """Build the note. Pure: no database, no network, no clock.

    The model supplies three fields. Everything structural around them -- who
    it is addressed to, the turnaround promise, the sign-off -- is assembled
    here, which is what keeps a price out of it by construction.
    """
    settings = settings or get_settings()

    name = _first_name(lead)
    greeting = f"Hi {name}," if name else "Hi there,"
    subject = f"Thanks for the call, {name}" if name else "Thanks for the call"

    turnaround = (
        f"I'm writing up the scope now — you'll hear back from me within "
        f"{settings.client_email_turnaround}."
    )
    signoff = f"— {settings.client_email_from_name}" if settings.client_email_from_name else ""

    return Message(
        subject=subject,
        body=_text(note, greeting, turnaround, signoff),
        html=_html_body(note, greeting, turnaround, signoff),
    )


def _text(note: ClientNote, greeting: str, turnaround: str, signoff: str) -> str:
    lines = [greeting, "", note.opening.strip()]

    if note.recap:
        lines += ["", "Here's what I took away:", ""]
        lines += [f"  • {item.strip()}" for item in note.recap]

    if note.correction_invite.strip():
        lines += ["", note.correction_invite.strip()]

    lines += ["", turnaround]
    if signoff:
        lines += ["", signoff]

    return "\n".join(lines) + "\n"


def _html_body(note: ClientNote, greeting: str, turnaround: str, signoff: str) -> str:
    """The note as HTML.

    Inline styles, no stylesheet: mail clients strip ``<style>`` unpredictably.
    Plainer than the operator's pack email on purpose -- this should read like
    a person wrote it, and a designed layout reads like a newsletter.
    """
    e = _html.escape
    ink, mute = "#1b2220", "#6b7772"

    bullets = ""
    if note.recap:
        items = "".join(
            f'<li style="margin-bottom:8px;">{e(item.strip())}</li>'
            for item in note.recap
        )
        bullets = (
            f'<p style="margin:0 0 10px;">Here\'s what I took away:</p>'
            f'<ul style="margin:0 0 18px;padding-left:22px;">{items}</ul>'
        )

    invite = (
        f'<p style="margin:0 0 18px;">{e(note.correction_invite.strip())}</p>'
        if note.correction_invite.strip() else ""
    )
    signed = (
        f'<p style="margin:22px 0 0;color:{mute};">{e(signoff)}</p>' if signoff else ""
    )

    return f"""<!doctype html>
<html><body style="margin:0;padding:24px;background:#ffffff;
 font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif;
 color:{ink};line-height:1.65;font-size:15px;">
<div style="max-width:520px;margin:0 auto;">
  <p style="margin:0 0 18px;">{e(greeting)}</p>
  <p style="margin:0 0 18px;">{e(note.opening.strip())}</p>
  {bullets}
  {invite}
  <p style="margin:0;">{e(turnaround)}</p>
  {signed}
</div>
</body></html>"""


# Tokens that mean the name field holds a company. Someone who typed
# "Northwind Foods Ltd" into it should get "Hi there," rather than
# "Hi Northwind," -- addressing a person by their employer's first word is a
# worse opening than not using a name at all.
_COMPANY_WORDS = {
    "ltd", "ltd.", "limited", "inc", "inc.", "llc", "l.l.c.", "plc", "corp",
    "corp.", "corporation", "co", "co.", "company", "gmbh", "bv", "b.v.",
    "sa", "s.a.", "ag", "pty", "srl", "oy", "ab", "as", "nv", "n.v.",
    "group", "holdings", "partners", "solutions", "technologies", "labs",
}


def _first_name(lead: Lead | None) -> str:
    """Their first name, or "" if we do not have one we trust.

    Three ways to fail closed, because "Hi there," costs nothing and a wrong
    name reads as a mail merge: the field looks like a company, it simply
    repeats the company they already gave us, or the first word is not
    name-shaped at all.
    """
    if lead is None or not lead.name or not lead.name.strip():
        return ""

    name = lead.name.strip()
    words = name.split()

    if any(word.lower().strip(",") in _COMPANY_WORDS for word in words):
        return ""
    if lead.company and name.casefold() == lead.company.strip().casefold():
        return ""

    first = words[0]
    return first if first.isalpha() and len(first) <= 20 else ""


def _now() -> datetime:
    return datetime.now(timezone.utc)
