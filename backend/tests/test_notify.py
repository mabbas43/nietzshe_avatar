import asyncio
import base64
import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.pipeline.notify import (
    EmailError,
    OutboxSender,
    ResendSender,
    failure_email,
    lead_email,
    lead_subject,
    make_sender,
    slugify,
)
from app.schemas.requirements import LeadRequirements
from app.schemas.transcript import TranscriptMessage

CONVERSATION_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")
MESSAGES = [
    TranscriptMessage(role="assistant", content="What are you building?"),
    TranscriptMessage(role="user", content="An <b>invoice</b> bot."),
]
LEAD = LeadRequirements(
    name="Sarah <Chen>",
    email="sarah@brightlane.co",
    company="Brightlane",
    problem_summary="Automate supplier invoices.",
    lead_quality="hot",
    open_questions=["Where do POs live?"],
)
SETTINGS = Settings(
    resend_api_key="re_test", notify_email="m@example.com", from_email="agent@example.com"
)


def test_subject_follows_the_spec_format() -> None:
    assert lead_subject(LEAD) == "[hot] New lead: Sarah <Chen> — Brightlane"
    assert lead_subject(LeadRequirements(problem_summary="x" * 60)) == (
        "[unrated] New lead: Unknown — " + "x" * 40
    )


def test_slugify_falls_back() -> None:
    assert slugify("Sarah Chen", "Brightlane", fallback="abc") == "sarah-chen"
    assert slugify(None, "", fallback="abc") == "abc"


def test_lead_email_attaches_prd_and_transcript_and_escapes_html() -> None:
    email = lead_email(CONVERSATION_ID, LEAD, "# PRD", MESSAGES)

    assert [a.filename for a in email.attachments] == [
        "prd-sarah-chen.md",
        "transcript-sarah-chen.md",
    ]
    assert email.attachments[0].content == "# PRD"
    assert "Client: An <b>invoice</b> bot." in email.attachments[1].content
    assert "Sarah &lt;Chen&gt;" in email.html
    assert "<Chen>" not in email.html
    assert "Where do POs live?" in email.text
    assert email.idempotency_key == f"lead-{CONVERSATION_ID}"


def test_failure_email_carries_error_and_transcript() -> None:
    email = failure_email(CONVERSATION_ID, "LLMError('down')", MESSAGES)

    assert email.subject.startswith("[failed]")
    assert "LLMError('down')" in email.text
    assert email.attachments[0].filename == "transcript-12345678.md"
    assert email.idempotency_key is None


def test_sender_requires_configuration() -> None:
    with pytest.raises(EmailError):
        ResendSender(Settings(resend_api_key="", notify_email=None, from_email=None))


async def test_sender_posts_to_resend_with_base64_attachments() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "email_1"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await ResendSender(SETTINGS, client).send(lead_email(CONVERSATION_ID, LEAD, "# PRD", MESSAGES))

    request = requests[0]
    payload = json.loads(request.content)
    assert request.headers["Authorization"] == "Bearer re_test"
    assert request.headers["Idempotency-Key"] == f"lead-{CONVERSATION_ID}"
    assert payload["to"] == ["m@example.com"]
    assert base64.b64decode(payload["attachments"][0]["content"]).decode() == "# PRD"


async def test_sender_raises_on_error_status() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(422, text="bad from"))
    )

    with pytest.raises(EmailError, match="422"):
        await ResendSender(SETTINGS, client).send(failure_email(CONVERSATION_ID, "x", MESSAGES))


def _only_folder(directory: Path) -> Path:
    (folder,) = list(directory.iterdir())
    return folder


async def test_outbox_sender_writes_email_and_attachments(tmp_path: Path) -> None:
    email = lead_email(CONVERSATION_ID, LEAD, "# PRD", MESSAGES)
    await OutboxSender(tmp_path).send(email)
    folder = await asyncio.to_thread(_only_folder, tmp_path)
    files = sorted(p.name for p in await asyncio.to_thread(lambda: list(folder.iterdir())))
    assert files == sorted(["email.txt", "email.html", *(a.filename for a in email.attachments)])
    text = await asyncio.to_thread((folder / "email.txt").read_text)
    assert text.startswith(f"Subject: {email.subject}")


def test_make_sender_picks_resend_when_configured() -> None:
    settings = Settings(
        resend_api_key="re_x", notify_email="me@example.com", from_email="bot@example.com"
    )
    assert isinstance(make_sender(settings), ResendSender)


def test_make_sender_falls_back_to_outbox_in_dev(tmp_path: Path) -> None:
    settings = Settings(resend_api_key="", env="dev", outbox_dir=str(tmp_path))
    sender = make_sender(settings)
    assert isinstance(sender, OutboxSender)
    assert sender.directory == tmp_path


def test_make_sender_refuses_outbox_in_prod() -> None:
    with pytest.raises(EmailError):
        make_sender(Settings(resend_api_key="", env="prod"))
