"""Getting the finished pack out of the database and into an inbox.

Generation ends with ten rows in ``artifacts``. That is not a deliverable --
nobody is watching Postgres, and ``/operator`` has to be opened by someone who
already knows to look. This module closes the last leg: once the pack is
written, it is mailed to the operator.

What lands:

* a plain-text body -- the decision, the band, the lead score, and what the
  pack could not settle. Always present, because it is what a text-only client
  shows and the only thing the console sender can print;
* the same summary as HTML, for everything else;
* the documents themselves, as loose Markdown files. Markdown rather than a
  rendered page because it is the form you want if any of it is going to be
  edited and sent on, and loose rather than zipped because an attachment you
  can read in the mail client is one you actually read.

Three of those files are not pack documents:

* ``00-lead-score.md`` -- fit, budget and urgency, with the evidence behind
  each. The thing you read first when deciding what to do with the week;
* ``00-scoped-prd.md`` -- the pipeline's own PRD, which carries the reviewed
  price band and the architecture diagram;
* ``02-prd.md`` and the other nine are the client pack.

Architecture diagrams travel as ``mermaid`` fenced blocks inside the Markdown.
Nothing renders them in a mail client, and that is fine: they render in GitHub,
in any Markdown editor, and in mermaid.live, which is where they would be
edited anyway. See :mod:`graph.mermaid` for what happens to one that does not
parse.

Delivery is recorded on the interview, so a redeploy between writing the pack
and sending it does not lose the mail: :func:`recover_deliveries` looks for
exactly the rows where it never happened. A sender that only logs (the console
default) never sets the timestamp -- claiming a delivery that did not occur is
worse than no delivery at all, because nobody goes looking for mail they have
been told was sent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.services.email import Attachment, EmailError, Sender, get_sender
from db.base import SessionLocal, advisory_lock
from db.models import Artifact, Interview, Lead, Proposal
from graph.pack import PACK
from graph.schemas import LeadScore

MARKDOWN = "text/markdown"

logger = logging.getLogger(__name__)


class DeliveryError(RuntimeError):
    """The pack could not be delivered."""


@dataclass(frozen=True)
class Delivery:
    """What happened to one pack.

    ``sent`` is true only when a sender that actually reaches an inbox accepted
    the message. ``reason`` explains every other outcome, and is what the
    operator endpoint reports back.
    """

    interview_id: Any
    sent: bool
    to: str | None = None
    reason: str | None = None
    attachments: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Message:
    """A composed pack email, before anything tries to send it."""

    subject: str
    body: str
    html: str
    attachments: list[Attachment]


# --- the public entry points ---------------------------------------------


def deliver_pack(
    interview_id: Any,
    *,
    force: bool = False,
    settings: Settings | None = None,
    sender: Sender | None = None,
) -> Delivery:
    """Mail one interview's pack to the operator. Opens its own session.

    Raises :class:`DeliveryError` for the things a caller asked for and cannot
    have -- an interview that does not exist, a pack that was never written.
    A send that fails is recorded on the row and returned as an unsent
    :class:`Delivery`, because the pack itself is intact and worth retrying.

    ``force`` re-sends a pack that already went out, which is what the operator
    endpoint does when a message was lost in transit.
    """
    settings = settings or get_settings()

    if not settings.pack_email_enabled:
        return Delivery(interview_id, False, reason="PACK_EMAIL_ENABLED is off")
    if not settings.operator_email:
        return Delivery(
            interview_id, False,
            reason="OPERATOR_EMAIL is not set, so there is nowhere to send it",
        )

    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        if interview is None:
            raise DeliveryError(f"interview {interview_id} does not exist")

        if interview.pack_emailed_at and not force:
            return Delivery(
                interview_id, False, to=settings.operator_email,
                reason=f"already delivered at {interview.pack_emailed_at:%Y-%m-%d %H:%M} UTC",
            )

        documents = list(
            session.scalars(
                select(Artifact)
                .where(Artifact.interview_id == interview.id)
                .order_by(Artifact.number)
            ).all()
        )
        if not documents:
            raise DeliveryError(f"interview {interview_id} has no pack to send")

        message = compose(
            interview=interview,
            lead=interview.lead,
            proposal=interview.proposal,
            documents=documents,
            settings=settings,
        )

        post = sender or get_sender()
        try:
            post.send(
                to=settings.operator_email,
                subject=message.subject,
                body=message.body,
                html=message.html,
                attachments=message.attachments,
            )
        except Exception as exc:
            interview.pack_email_error = f"{type(exc).__name__}: {exc}"
            session.commit()
            logger.exception("pack delivery failed for interview %s", interview_id)
            return Delivery(
                interview_id, False, to=settings.operator_email,
                reason=interview.pack_email_error,
            )

        names = [a.filename for a in message.attachments]

        # The console sender logged the mail; it did not send it. Recording a
        # delivery here would be a lie the operator acts on, so the row keeps
        # saying "not yet" and the sweep is the thing told to stand down.
        if not post.delivers:
            interview.pack_email_error = None
            session.commit()
            logger.warning(
                "pack for interview %s was logged, not sent -- EMAIL_SENDER=%s "
                "does not deliver. Set EMAIL_SENDER=smtp to actually mail it.",
                interview_id, post.name,
            )
            return Delivery(
                interview_id, False, to=settings.operator_email,
                reason=f"logged only: the {post.name} sender does not deliver mail",
                attachments=names,
            )

        interview.pack_emailed_at = _now()
        interview.pack_email_error = None
        session.commit()

        logger.info(
            "pack for interview %s delivered to %s (%d attachment(s): %s)",
            interview_id, settings.operator_email, len(names), ", ".join(names),
        )
        return Delivery(
            interview_id, True, to=settings.operator_email, attachments=names,
        )
    finally:
        session.close()


def deliver_quietly(interview_id: Any) -> Delivery | None:
    """Background entry point. Never raises; the pack is already stored."""
    try:
        return deliver_pack(interview_id)
    except Exception:
        logger.exception("pack delivery failed for interview %s", interview_id)
        return None


# --- recovery -------------------------------------------------------------


def find_undelivered(session: Session, *, limit: int = 10) -> list[Any]:
    """Interviews with a complete pack that was never mailed.

    "Complete" is the same bar the operator queue applies: ten usable rows. A
    pack still missing documents belongs to the pack recovery sweep, which runs
    first and will mail it on the next pass once it is whole -- sending nine
    documents and a gap would spend the one delivery on an incomplete pack.
    """
    usable = (
        select(
            Artifact.interview_id.label("interview_id"),
            func.count().label("rows"),
        )
        .where(Artifact.error.is_(None))
        .group_by(Artifact.interview_id)
        .subquery()
    )

    return list(
        session.scalars(
            select(Interview.id)
            .join(usable, usable.c.interview_id == Interview.id)
            .where(
                Interview.pack_emailed_at.is_(None),
                usable.c.rows >= len(PACK),
            )
            .order_by(Interview.created_at)
            .limit(limit)
        ).all()
    )


# Namespaced so it cannot collide with the pipeline or pack sweeps, which run
# from the same startup thread moments earlier.
DELIVERY_LOCK_KEY = 0x6474615F736E64  # "dta_snd"


def recover_deliveries(limit: int = 10) -> list[Any]:
    """Mail the packs that were written but never sent. Returns those delivered.

    The third of the startup sweeps, and the one with the shortest window: the
    pack is written in a daemon thread and mailed at the end of it, so a
    redeploy in those few seconds leaves a perfectly good pack sitting in
    Postgres with nobody told about it.
    """
    settings = get_settings()
    if not (settings.pack_email_enabled and settings.operator_email):
        return []

    # A sender that only logs would make this sweep re-log every undelivered
    # pack on every boot, for ever, without ever clearing one.
    try:
        post = get_sender()
    except EmailError:
        logger.exception("pack delivery recovery: no usable sender")
        return []
    if not post.delivers:
        logger.info(
            "pack delivery recovery: EMAIL_SENDER=%s does not deliver, skipping",
            post.name,
        )
        return []

    session = SessionLocal()
    try:
        with advisory_lock(session, DELIVERY_LOCK_KEY) as acquired:
            if not acquired:
                logger.info("pack delivery recovery already running elsewhere; skipping")
                return []

            ids = find_undelivered(session, limit=limit)
            if not ids:
                return []

            logger.warning(
                "pack delivery: %d pack(s) written but never sent: %s",
                len(ids), ", ".join(str(i) for i in ids),
            )

            delivered: list[Any] = []
            for interview_id in ids:
                try:
                    if deliver_pack(interview_id, settings=settings, sender=post).sent:
                        delivered.append(interview_id)
                except Exception:
                    logger.exception("pack delivery recovery failed for %s", interview_id)

            return delivered
    finally:
        session.close()


# --- composing ------------------------------------------------------------


def compose(
    *,
    interview: Interview,
    lead: Lead | None,
    proposal: Proposal | None,
    documents: list[Artifact],
    settings: Settings | None = None,
) -> Message:
    """Build the message. Pure: no database, no network, no clock."""
    settings = settings or get_settings()

    who = _who(lead)
    unknowns = _dedupe(u for doc in documents for u in (doc.unknowns or []))
    failed = [doc for doc in documents if doc.error]
    band = _band(proposal)
    score = _lead_score(proposal)

    decision = (proposal.decision if proposal else "pending") or "pending"
    subject = f"Scoping pack — {who} — {decision}"
    if band:
        subject += f", {band}"

    body = _text_body(
        who=who, interview=interview, proposal=proposal, documents=documents,
        unknowns=unknowns, failed=failed, band=band, score=score,
    )
    html = _html_body(
        who=who, interview=interview, proposal=proposal, documents=documents,
        unknowns=unknowns, failed=failed, band=band, score=score,
    )

    attachments = _markdown_files(
        who=who, lead=lead, proposal=proposal, documents=documents, score=score
    )

    # Over the cap the host refuses the whole message, which would cost the
    # summary as well as the files. The summary carries the decision and the
    # band, so it is the half worth keeping.
    total = sum(len(a.content) for a in attachments)
    if total > settings.pack_email_max_attachment_bytes:
        logger.warning(
            "pack for interview %s is %d bytes of attachments, over the %d cap; "
            "sending the summary alone",
            interview.id, total, settings.pack_email_max_attachment_bytes,
        )
        note = (
            f"\n\nThe attachments ({total:,} bytes) were over the "
            f"{settings.pack_email_max_attachment_bytes:,} byte limit and were "
            f"dropped. The full pack is in the operator queue."
        )
        body += note
        html = html.replace("</body>", f"<p>{note.strip()}</p></body>")
        attachments = []

    return Message(subject=subject, body=body, html=html, attachments=attachments)


def _text_body(
    *,
    who: str,
    interview: Interview,
    proposal: Proposal | None,
    documents: list[Artifact],
    unknowns: list[str],
    failed: list[Artifact],
    band: str,
    score: LeadScore | None,
) -> str:
    raw = interview.raw_payload or {}
    lines = [
        f"Scoping pack for {who}",
        "",
        f"Interview:  {interview.conversation_id} ({interview.tier}, "
        f"{_length(raw.get('duration_seconds'))})",
        f"Decision:   {(proposal.decision if proposal else 'pending') or 'pending'}",
    ]
    if band:
        lines.append(f"Band:       {band} (estimate, not an offer)")

    lines += ["", "Lead score", ""]
    if score is None:
        lines.append("  Not assessed.")
    else:
        for name, signal in score.all:
            lines.append(f"  {name + ':':<10} {signal.render()}")
        if score.priority is not None:
            lines.append(f"  {'priority:':<10} {score.priority:.2f} (mean of the above)")
        for name, signal in score.all:
            if signal.rationale.strip():
                lines.append(f"      {name} — {signal.rationale.strip()}")

    if _standalone_rationale(proposal, score):
        lines += ["", proposal.rationale.strip()]

    lines += ["", f"The pack ({len(documents)} documents)", ""]
    for doc in documents:
        mark = " [FAILED]" if doc.error else ""
        lines.append(f"  {doc.number:02d}. {doc.title}{mark}")
        if doc.summary:
            lines.append(f"      {doc.summary.strip()}")

    if unknowns:
        lines += ["", f"What this pack could not settle ({len(unknowns)})", ""]
        lines += [f"  - {u}" for u in unknowns[:15]]
        if len(unknowns) > 15:
            lines.append(f"  ... and {len(unknowns) - 15} more, in the pack itself.")

    if failed:
        lines += [
            "",
            f"{len(failed)} document(s) failed to generate: "
            + ", ".join(d.title for d in failed)
            + ". Regenerate them from the operator queue.",
        ]

    lines += [
        "",
        "Attached, as Markdown: 00-lead-score.md, 00-scoped-prd.md (the band "
        "and the architecture diagram), and the pack. Diagrams are mermaid "
        "fenced blocks — they render in GitHub or mermaid.live, not in mail.",
        "",
        "Written by an AI consultant from a recorded interview. The band is not "
        "an offer until you have reviewed it. The lead has had only a short "
        "note saying what was understood — no scope, no price.",
    ]
    return "\n".join(lines)


def _html_body(
    *,
    who: str,
    interview: Interview,
    proposal: Proposal | None,
    documents: list[Artifact],
    unknowns: list[str],
    failed: list[Artifact],
    band: str,
    score: LeadScore | None,
) -> str:
    """The summary as HTML.

    Styles are inline rather than in a stylesheet: mail clients strip ``<style>``
    unpredictably, and a summary that arrives unstyled in Gmail is worse than
    one that never relied on the sheet.
    """
    import html as _html

    e = _html.escape
    raw = interview.raw_payload or {}
    ink, mute, rule = "#1b2220", "#6b7772", "#e0e2dd"

    rows = "".join(
        f'<tr><td style="padding:2px 14px 2px 0;color:{mute};'
        f'font:12px ui-monospace,Menlo,monospace;white-space:nowrap;">{e(label)}</td>'
        f'<td style="padding:2px 0;color:{ink};font-size:14px;">{e(value)}</td></tr>'
        for label, value in [
            ("interview", f"{interview.conversation_id} ({interview.tier}, "
                          f"{_length(raw.get('duration_seconds'))})"),
            ("decision", (proposal.decision if proposal else "pending") or "pending"),
            ("band", band or "—"),
            *_score_lines(score),
        ]
    )

    # The rationale behind each axis, under the table. An operator triaging a
    # queue reads the numbers; one deciding what to do reads why.
    reasons = "".join(
        f'<p style="margin:0 0 6px;font-size:13px;color:{mute};">'
        f'<strong style="color:{ink};">{e(name)}</strong> — {e(signal.rationale.strip())}</p>'
        for name, signal in (score.all if score else [])
        if signal.rationale.strip()
    )
    if reasons:
        reasons = f'<div style="margin:0 0 20px;">{reasons}</div>'

    items = "".join(
        f'<li style="margin-bottom:10px;">'
        f'<span style="color:{ink};font-weight:600;">{doc.number:02d}. {e(doc.title)}</span>'
        + ('<span style="color:#b03030;font-size:12px;"> — failed to generate</span>'
           if doc.error else "")
        + (f'<br><span style="color:{mute};font-size:13px;">{e(doc.summary.strip())}</span>'
           if doc.summary else "")
        + "</li>"
        for doc in documents
    )

    gaps = ""
    if unknowns:
        shown = "".join(
            f'<li style="margin-bottom:5px;">{e(u)}</li>' for u in unknowns[:15]
        )
        more = (
            f'<p style="color:{mute};font-size:13px;margin:8px 0 0;">'
            f"…and {len(unknowns) - 15} more, in the pack itself.</p>"
            if len(unknowns) > 15 else ""
        )
        gaps = (
            f'<h2 style="font-size:15px;color:{ink};margin:28px 0 10px;">'
            f"What this pack could not settle ({len(unknowns)})</h2>"
            f'<ol style="margin:0;padding-left:20px;font-size:14px;">{shown}</ol>{more}'
        )

    broken = ""
    if failed:
        broken = (
            f'<p style="margin:22px 0 0;padding:10px 14px;background:#fdf3f3;'
            f'border-left:3px solid #b03030;font-size:13px;color:{ink};">'
            f"{len(failed)} document(s) failed to generate: "
            f"{e(', '.join(d.title for d in failed))}. "
            "Regenerate them from the operator queue.</p>"
        )

    rationale = ""
    if _standalone_rationale(proposal, score):
        rationale = (
            f'<p style="margin:0 0 20px;font-size:14px;color:{ink};'
            f'border-left:2px solid {rule};padding-left:14px;">'
            f"{e(proposal.rationale.strip())}</p>"
        )

    return f"""<!doctype html>
<html><body style="margin:0;padding:24px;background:#fbfbf9;
 font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif;
 color:#3d4744;line-height:1.6;">
<div style="max-width:640px;margin:0 auto;">
  <p style="font:11px ui-monospace,Menlo,monospace;letter-spacing:.12em;
   text-transform:uppercase;color:#1f4e6b;margin:0 0 6px;">Scoping pack</p>
  <h1 style="font:500 26px ui-serif,Georgia,serif;color:{ink};margin:0 0 18px;">
   {e(who)}</h1>
  <table style="border-collapse:collapse;margin:0 0 14px;">{rows}</table>
  {reasons}
  {rationale}
  <h2 style="font-size:15px;color:{ink};margin:0 0 10px;padding-top:16px;
   border-top:1px solid {rule};">The pack ({len(documents)} documents)</h2>
  <ol style="margin:0;padding-left:20px;font-size:14px;">{items}</ol>
  {gaps}
  {broken}
  <p style="margin:28px 0 0;padding-top:16px;border-top:1px solid {rule};
   font-size:13px;color:{mute};">
   Attached as Markdown: <strong>00-lead-score.md</strong>,
   <strong>00-scoped-prd.md</strong> — which carries the band and the
   architecture diagram — and the pack. Diagrams travel as <code>mermaid</code>
   fenced blocks: they render in GitHub or mermaid.live, not in mail.
   Written by an AI consultant from a recorded interview. The band is not an
   offer until you have reviewed it. The lead has had only a short note saying
   what was understood — no scope, no price.</p>
</div>
</body></html>"""


def _markdown_files(
    *,
    who: str,
    lead: Lead | None,
    proposal: Proposal | None,
    documents: list[Artifact],
    score: LeadScore | None,
) -> list[Attachment]:
    """Everything worth reading, as loose Markdown.

    Numbered so they sort into reading order in a mail client's attachment
    strip. The two ``00-`` files come first because they are what gets read
    first: the score decides whether the rest is worth opening, and the scoped
    PRD carries the band and the architecture diagram.
    """
    files = [
        Attachment("00-lead-score.md", _score_md(who, lead, score), MARKDOWN),
    ]

    if proposal and proposal.prd:
        files.append(
            Attachment("00-scoped-prd.md", _bytes(proposal.prd.strip()), MARKDOWN)
        )

    files += [
        Attachment(f"{doc.number:02d}-{doc.slug}.md", _doc_md(doc), MARKDOWN)
        for doc in documents
    ]
    return files


def _doc_md(doc: Artifact) -> bytes:
    """One pack document as a standalone file.

    The title is added as an H1 here: the stored body deliberately has none,
    because the operator queue's page supplies it, and a bare file would
    otherwise arrive untitled.
    """
    parts = [f"# {doc.title}"]
    if doc.summary:
        parts.append(f"_{doc.summary.strip()}_")
    if doc.error:
        parts.append(f"> This document failed to generate: {doc.error}")
    parts.append((doc.body or "").strip())
    if doc.unknowns:
        parts.append(
            "## Open questions\n\n" + "\n".join(f"- {u}" for u in doc.unknowns)
        )
    return _bytes("\n\n".join(p for p in parts if p))


def _score_md(who: str, lead: Lead | None, score: LeadScore | None) -> bytes:
    """The lead score as its own document: three axes, with the evidence.

    Written out even when nothing was scored. "This was not assessed" is a
    fact an operator needs; a missing file reads as an oversight and sends
    them looking through the pack for a number that was never there.
    """
    lines = [f"# Lead score — {who}", ""]

    if lead:
        known = [x for x in (lead.name, lead.company, lead.email) if x]
        if known:
            lines += [" · ".join(known), ""]

    if score is None:
        lines += [
            "_This interview was not scored._ It predates lead scoring, or the "
            "scoring step failed — see the pipeline logs for the run.",
            "",
        ]
        return _bytes("\n".join(lines))

    lines += ["| Axis | Score | Band |", "| --- | --- | --- |"]
    lines += [
        f"| {name.title()} | {'—' if s.score is None else f'{s.score:.2f}'} | {s.band} |"
        for name, s in score.all
    ]
    if score.priority is not None:
        lines += ["", f"Priority (mean of what was established): **{score.priority:.2f}**"]

    unknown = [name for name, s in score.all if s.score is None]
    if unknown:
        lines += [
            "",
            f"**Not established on the call: {', '.join(unknown)}.** "
            "Unscored is not the same as low — the interview never got there.",
        ]

    for name, signal in score.all:
        lines += ["", f"## {name.title()} — {signal.render()}", ""]
        lines.append(signal.rationale.strip() or "_No rationale given._")
        if signal.evidence:
            lines += ["", "**From the call:**", ""]
            lines += [f"- {item}" for item in signal.evidence]

    lines += [
        "",
        "---",
        "",
        "Scored by an AI consultant from a recorded interview. Fit is the score "
        "the pipeline actually routed on; budget and urgency are triage "
        "information and gate nothing.",
    ]
    return _bytes("\n".join(lines))


def _bytes(text: str) -> bytes:
    return (text.rstrip() + "\n").encode("utf-8")


def _lead_score(proposal: Proposal | None) -> LeadScore | None:
    """Rebuild the stored score. ``None`` for a row that predates scoring.

    Defensive about its own column: these rows outlive the schema that wrote
    them, and an operator losing the whole pack email because one JSON blob
    changed shape would be a poor trade for a stricter parse.
    """
    if proposal is None or not proposal.lead_score:
        return None
    try:
        return LeadScore(**proposal.lead_score)
    except Exception:
        logger.warning(
            "lead score for proposal %s did not parse; sending the pack without it",
            proposal.id, exc_info=True,
        )
        return None


def _standalone_rationale(proposal: Proposal | None, score: LeadScore | None) -> bool:
    """Whether the proposal's rationale is worth printing on its own.

    It usually is not. ``decision.rationale`` is copied from the fit
    assessment, which the lead score already prints under "fit" -- so without
    this the operator reads the same paragraph twice in one email and starts
    skimming the part that matters.
    """
    if proposal is None or not proposal.rationale or not proposal.rationale.strip():
        return False
    if score is None:
        return True
    return " ".join(proposal.rationale.split()) != " ".join(score.fit.rationale.split())


def _score_lines(score: LeadScore | None) -> list[tuple[str, str]]:
    """The three axes as label/value pairs, for the summary tables."""
    if score is None:
        return [("lead score", "not assessed")]
    return [(name, signal.render()) for name, signal in score.all]


# --- small helpers --------------------------------------------------------


def _dedupe(values: Any) -> list[str]:
    """Unique, in the order first seen, compared case- and space-insensitively.

    Ten documents written from one interview land on the same gap repeatedly --
    the same missing integration, the same unnamed system of record. Listing it
    ten times buries the nine other things nobody asked about.
    """
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        text = (value or "").strip()
        key = " ".join(text.lower().split())
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _who(lead: Lead | None) -> str:
    if lead:
        return lead.company or lead.name or lead.email or "an unidentified lead"
    return "an unidentified lead"


def _band(proposal: Proposal | None) -> str:
    if not proposal or proposal.price_low is None:
        return ""
    currency = proposal.currency or "USD"
    high = proposal.price_high if proposal.price_high is not None else proposal.price_low
    return f"{currency.upper()} {proposal.price_low:,}–{high:,}"


def _length(seconds: Any) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "length unknown"
    return f"{total // 60}:{total % 60:02d}"


def _now() -> datetime:
    return datetime.now(timezone.utc)
