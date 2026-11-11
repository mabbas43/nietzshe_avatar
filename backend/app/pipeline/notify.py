"""Lead and failure emails to Muhammad, sent through Resend (SPEC section 13, step 6)."""

import asyncio
import base64
import html
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import httpx

from app.config import Settings
from app.pipeline.extractor import render_transcript
from app.schemas.requirements import LeadRequirements
from app.schemas.transcript import TranscriptMessage

RESEND_URL = "https://api.resend.com/emails"

logger = logging.getLogger(__name__)


class EmailError(Exception):
    pass


@dataclass(frozen=True)
class Attachment:
    filename: str
    content: str


@dataclass(frozen=True)
class Email:
    subject: str
    text: str
    html: str
    attachments: list[Attachment] = field(default_factory=list)
    # Resend drops a second send with the same key, so a re-run can't duplicate an email.
    idempotency_key: str | None = None


class EmailSender(Protocol):
    async def send(self, email: Email) -> None: ...


class ResendSender:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        if not (settings.resend_api_key and settings.notify_email and settings.from_email):
            raise EmailError("RESEND_API_KEY, NOTIFY_EMAIL and FROM_EMAIL must all be set")
        self._api_key = settings.resend_api_key
        self._to = str(settings.notify_email)
        self._from = str(settings.from_email)
        self._client = client or httpx.AsyncClient(timeout=30)

    async def send(self, email: Email) -> None:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if email.idempotency_key:
            headers["Idempotency-Key"] = email.idempotency_key
        payload = {
            "from": self._from,
            "to": [self._to],
            "subject": email.subject,
            "text": email.text,
            "html": email.html,
            "attachments": [
                {
                    "filename": a.filename,
                    "content": base64.b64encode(a.content.encode()).decode(),
                }
                for a in email.attachments
            ],
        }
        try:
            response = await self._client.post(RESEND_URL, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise EmailError(f"Resend request failed: {exc}") from exc
        if response.status_code >= 400:
            raise EmailError(f"Resend returned {response.status_code}: {response.text[:300]}")


class OutboxSender:
    """Dev-only sender: writes each email and its attachments to a folder instead of sending.

    Lets the whole flow run locally without a Resend key. Never used when ENV=prod.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    async def send(self, email: Email) -> None:
        await asyncio.to_thread(self._write, email)

    def _write(self, email: Email) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        folder = self.directory / f"{stamp}-{slugify(email.subject, fallback='email')}"
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "email.txt").write_text(f"Subject: {email.subject}\n\n{email.text}\n")
        (folder / "email.html").write_text(email.html)
        for attachment in email.attachments:
            (folder / Path(attachment.filename).name).write_text(attachment.content)
        logger.info("email written to outbox: %s", folder)


def make_sender(settings: Settings) -> EmailSender:
    """Resend when configured. Without it, dev/test fall back to a local outbox; prod fails."""
    if settings.resend_api_key and settings.notify_email and settings.from_email:
        return ResendSender(settings)
    if settings.env == "prod":
        raise EmailError("RESEND_API_KEY, NOTIFY_EMAIL and FROM_EMAIL must all be set in prod")
    logger.warning("Resend not configured; emails go to the outbox at %s", settings.outbox_dir)
    return OutboxSender(Path(settings.outbox_dir))


def slugify(*candidates: str | None, fallback: str) -> str:
    for candidate in candidates:
        slug = re.sub(r"[^a-z0-9]+", "-", (candidate or "").lower()).strip("-")
        if slug:
            return slug[:40].strip("-")
    return fallback


def transcript_markdown(conversation_id: uuid.UUID, messages: list[TranscriptMessage]) -> str:
    return f"# Transcript — conversation {conversation_id}\n\n" + render_transcript(
        messages
    ).replace("\n", "\n\n")


def lead_subject(lead: LeadRequirements) -> str:
    quality = lead.lead_quality or "unrated"
    name = lead.name or "Unknown"
    about = lead.company or (lead.problem_summary or "no summary")[:40]
    return f"[{quality}] New lead: {name} — {about}"


def _summary_rows(lead: LeadRequirements) -> list[tuple[str, str]]:
    contact = ", ".join(
        part
        for part in (lead.name, str(lead.email) if lead.email else None, lead.role, lead.company)
        if part
    )
    return [
        ("Contact", contact or "not given"),
        ("Problem", lead.problem_summary or "not given"),
        ("Budget", lead.budget_range),
        ("Timeline", lead.timeline or "not given"),
        (
            "Lead quality",
            f"{lead.lead_quality or 'unrated'}"
            + (f" — {lead.lead_quality_reason}" if lead.lead_quality_reason else ""),
        ),
    ]


def lead_email(
    conversation_id: uuid.UUID,
    lead: LeadRequirements,
    prd_markdown: str,
    messages: list[TranscriptMessage],
) -> Email:
    slug = slugify(lead.name, lead.company, fallback=str(conversation_id)[:8])
    rows = _summary_rows(lead)
    questions = lead.open_questions or ["none"]

    text = "\n".join(f"{label}: {value}" for label, value in rows)
    text += "\n\nOpen questions:\n" + "\n".join(f"- {q}" for q in questions)
    text += "\n\nPRD and transcript attached."

    esc = html.escape
    body = "".join(f"<p><b>{esc(label)}:</b> {esc(value)}</p>" for label, value in rows)
    body += "<p><b>Open questions:</b></p><ul>"
    body += "".join(f"<li>{esc(q)}</li>" for q in questions)
    body += "</ul><p>PRD and transcript attached.</p>"

    return Email(
        subject=lead_subject(lead),
        text=text,
        html=body,
        attachments=[
            Attachment(f"prd-{slug}.md", prd_markdown),
            Attachment(f"transcript-{slug}.md", transcript_markdown(conversation_id, messages)),
        ],
        idempotency_key=f"lead-{conversation_id}",
    )


def failure_email(
    conversation_id: uuid.UUID, error: str, messages: list[TranscriptMessage]
) -> Email:
    slug = str(conversation_id)[:8]
    text = (
        f"The post-call pipeline failed for conversation {conversation_id}.\n\n"
        f"Error: {error}\n\nThe raw transcript is attached."
    )
    return Email(
        subject=f"[failed] Lead pipeline failed — conversation {slug}",
        text=text,
        html="<p>" + html.escape(text).replace("\n", "<br>") + "</p>",
        attachments=[
            Attachment(f"transcript-{slug}.md", transcript_markdown(conversation_id, messages))
        ],
        # No idempotency key: each failed run is a separate event Muhammad should hear about.
    )
