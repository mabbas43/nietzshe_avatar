"""Sending mail.

One small protocol with two implementations, chosen by ``EMAIL_SENDER``:

``console``  logs the message, including the link, at WARNING. The default,
             and what the tests and a local run use -- no credentials, no
             network, and the magic link is right there in the server output.
``smtp``     the real thing, over ``smtplib`` from the standard library. No new
             dependency, and it works with any host.

Adding a provider (Resend, SES, Postmark) means writing one class with a
``send`` method and naming it in ``_SENDERS``. Nothing above this module knows
which one is in use.

Delivery is synchronous and may raise. Both callers -- a verification link, and
the client pack -- treat a failure as a failure rather than swallowing it: one
would leave someone waiting for mail that is never coming, the other would
leave an operator believing a pack had been delivered when it had not.

Messages carry an optional HTML alternative and optional attachments, because
the pack is a readable summary in the body with the documents hanging off it.
A plain-text body is always required and always sent -- it is what a text-only
client, and the console sender, actually show.

``reply_to`` exists for the one message that asks for an answer: the note sent
to the lead after their call, which invites them to correct anything it got
wrong. ``EMAIL_FROM`` is usually a no-reply address, and inviting a reply to an
address that discards it is worse than not asking.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from functools import lru_cache
from typing import Protocol, Sequence

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class EmailError(RuntimeError):
    """The message could not be sent."""


@dataclass(frozen=True)
class Attachment:
    """One file hanging off a message.

    ``mimetype`` is the full type ("text/markdown", "application/zip"); it is
    split on the slash for :meth:`EmailMessage.add_attachment`, which wants the
    halves separately.
    """

    filename: str
    content: bytes
    mimetype: str = "application/octet-stream"

    @property
    def maintype(self) -> str:
        return self.mimetype.split("/", 1)[0]

    @property
    def subtype(self) -> str:
        _, _, subtype = self.mimetype.partition("/")
        return subtype or "octet-stream"


class Sender(Protocol):
    def send(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        html: str | None = None,
        attachments: Sequence[Attachment] = (),
        reply_to: str | None = None,
    ) -> None: ...

    @property
    def name(self) -> str: ...

    @property
    def delivers(self) -> bool:
        """Whether a sent message actually reaches an inbox.

        False for the console sender, which only logs. Callers use this to
        avoid telling someone to check mail that was never sent. It describes
        the server's configuration, not the recipient, so it is the same answer
        for every address and leaks nothing about who is a customer.
        """
        ...


class ConsoleSender:
    """Log the mail instead of sending it.

    WARNING rather than INFO on purpose: on a default log level the link still
    appears, which is the entire point of this sender.
    """

    @property
    def name(self) -> str:
        return "console"

    @property
    def delivers(self) -> bool:
        return False

    def send(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        html: str | None = None,
        attachments: Sequence[Attachment] = (),
        reply_to: str | None = None,
    ) -> None:
        files = "\n".join(
            f"  + {a.filename} ({a.mimetype}, {len(a.content):,} bytes)"
            for a in attachments
        )
        logger.warning(
            "EMAIL (not sent -- EMAIL_SENDER=console)\n"
            "  to:      %s\n"
            "%s"
            "  subject: %s\n"
            "%s%s",
            to,
            f"  reply-to: {reply_to}\n" if reply_to else "",
            subject,
            "\n".join(f"  | {line}" for line in body.splitlines()),
            f"\n{files}" if files else "",
        )


class SMTPSender:
    """Send over SMTP. Stdlib only."""

    def __init__(self, settings: Settings) -> None:
        missing = [
            name
            for name, value in (
                ("SMTP_HOST", settings.smtp_host),
                ("EMAIL_FROM", settings.email_from),
            )
            if not value
        ]
        if missing:
            raise EmailError(f"EMAIL_SENDER=smtp needs {', '.join(missing)}")

        self._settings = settings

    @property
    def name(self) -> str:
        return f"smtp:{self._settings.smtp_host}"

    @property
    def delivers(self) -> bool:
        return True

    def send(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        html: str | None = None,
        attachments: Sequence[Attachment] = (),
        reply_to: str | None = None,
    ) -> None:
        settings = self._settings

        message = EmailMessage()
        message["From"] = settings.email_from
        message["To"] = to
        message["Subject"] = subject
        if reply_to:
            message["Reply-To"] = reply_to
        message.set_content(body)

        # Order matters: the alternative has to be added while the message is
        # still text/plain, and the attachments after, or the HTML part ends up
        # as a sibling of the files rather than of the text.
        if html:
            message.add_alternative(html, subtype="html")
        for attachment in attachments:
            message.add_attachment(
                attachment.content,
                maintype=attachment.maintype,
                subtype=attachment.subtype,
                filename=attachment.filename,
            )

        try:
            if settings.smtp_use_ssl:
                server = smtplib.SMTP_SSL(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=settings.smtp_timeout,
                    context=ssl.create_default_context(),
                )
            else:
                server = smtplib.SMTP(
                    settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout
                )

            with server:
                if settings.smtp_use_starttls and not settings.smtp_use_ssl:
                    server.starttls(context=ssl.create_default_context())
                if settings.smtp_username:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailError(f"could not send mail via {settings.smtp_host}: {exc}") from exc

        logger.info(
            "sent %r to %s%s",
            subject, to,
            f" with {len(attachments)} attachment(s)" if attachments else "",
        )


_SENDERS = {
    "console": lambda settings: ConsoleSender(),
    "smtp": SMTPSender,
}


@lru_cache
def get_sender() -> Sender:
    settings = get_settings()
    choice = (settings.email_sender or "console").strip().lower()

    build = _SENDERS.get(choice)
    if build is None:
        raise EmailError(
            f"unknown EMAIL_SENDER {choice!r}; expected one of {', '.join(_SENDERS)}"
        )

    sender = build(settings)
    logger.info("email sender: %s", sender.name)
    return sender


def reset() -> None:
    """Drop the cached sender. For tests and for a changed configuration."""
    get_sender.cache_clear()
