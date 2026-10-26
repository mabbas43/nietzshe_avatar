"""Proving control of an email address.

Paying identifies a card; it says nothing about who is holding the browser.
The address is the only thing linking a person to their lead, so before a
*stored* entitlement can be handed out, the address has to be proven: we mail
a signed link, and whoever reads that inbox can click it.

Two endpoints:

``POST /verify/request``  send the link. Always answers the same way, whether
                          or not the address is known -- see below.
``POST /verify/confirm``  spend the link, mark the address proven, and hand
                          back whatever the lead is actually entitled to.

The free taster does not come through here. It is short, free and rate
limited, and an inbox round-trip before the free sample costs more than it
saves.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.services import tokens
from app.services.email import EmailError, get_sender
from app.services.entry import mark_verified, normalise_email
from app.services.ratelimit import limit
from db.base import get_session
from db.models import Lead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/verify", tags=["verification"])


class VerifyRequest(BaseModel):
    email: EmailStr


class VerifyRequested(BaseModel):
    sent: bool
    delivered: bool = Field(
        default=True,
        description=(
            "Whether the configured sender actually delivers mail. False under "
            "EMAIL_SENDER=console, where the link is logged instead. Derived "
            "from server configuration, so it is the same for every address."
        ),
    )


class ConfirmRequest(BaseModel):
    token: str


class ConfirmResponse(BaseModel):
    email: str
    verified: bool
    paid: bool
    # Present only when the lead has actually paid for an interview.
    access_token: str | None = None


def _link(settings: Settings, token: str) -> str:
    return f"{settings.public_base_url.rstrip('/')}/verify?token={token}"


def _body(settings: Settings, token: str) -> str:
    minutes = max(1, settings.verification_ttl_seconds // 60)
    return (
        "Here is your link to continue:\n\n"
        f"    {_link(settings, token)}\n\n"
        f"It works once and expires in {minutes} minutes.\n\n"
        "If you did not ask for this, you can ignore it -- nothing has been "
        "charged and nothing has been unlocked.\n"
    )


@router.post(
    "/request",
    response_model=VerifyRequested,
    dependencies=[Depends(limit("verify", per_hour="rate_limit_verify_per_hour"))],
)
def request_verification(
    body: VerifyRequest,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> VerifyRequested:
    """Mail a sign-in link to an address.

    Answers ``{"sent": true}` whatever happens, including for an address we
    have never seen. Saying "no such lead" would turn this endpoint into a
    customer list anyone could read an address at a time, and the honest
    answer buys the caller nothing they do not already know.

    A lead row is *not* created here. Creating one on an unauthenticated POST
    would let a stranger fill the table with addresses that have never asked
    for anything; the row is made when someone actually books a call.
    """
    address = normalise_email(str(body.email))
    lead = session.scalar(select(Lead).where(Lead.email == address)) if address else None

    delivers = get_sender().delivers

    if lead is None:
        logger.info("verification requested for an unknown address; answering as sent")
        return VerifyRequested(sent=True, delivered=delivers)

    token = tokens.issue(
        {"lead_id": str(lead.id)},
        secret=settings.session_token_secret,
        ttl_seconds=settings.verification_ttl_seconds,
        audience=tokens.VERIFY,
    )

    try:
        get_sender().send(
            to=lead.email,
            subject="Your link to continue",
            body=_body(settings, token),
        )
    except EmailError as exc:
        # Not swallowed: the caller is about to sit and wait for mail that is
        # never coming, and they should be told to try again instead.
        logger.error("could not send verification mail to lead %s: %s", lead.id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "code": "email_failed",
                "message": "Could not send the email just now. Try again shortly.",
            },
        ) from exc

    return VerifyRequested(sent=True, delivered=delivers)


@router.post("/confirm", response_model=ConfirmResponse)
def confirm_verification(
    body: ConfirmRequest,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> ConfirmResponse:
    """Spend a link, and hand back the entitlement it unlocks.

    An access token comes back only if the lead has paid. Verifying an unpaid
    address is still worth doing -- it is how someone proves the address before
    paying -- but it does not by itself buy an interview.
    """
    try:
        claims = tokens.verify(
            body.token,
            secret=settings.session_token_secret,
            audience=tokens.VERIFY,
        )
    except tokens.TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "bad_link", "message": f"This link is not usable: {exc}"},
        ) from exc

    try:
        lead_id = uuid.UUID(str(claims.get("lead_id")))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "bad_link", "message": "This link is malformed."},
        ) from exc

    lead = session.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "unknown_lead", "message": "This link names an unknown lead."},
        )

    mark_verified(session, lead)

    access_token = None
    if lead.is_paid:
        access_token = tokens.issue(
            {"lead_id": str(lead.id), "tier": "full"},
            secret=settings.session_token_secret,
            ttl_seconds=settings.session_token_ttl_seconds,
            audience=tokens.ACCESS,
        )

    return ConfirmResponse(
        email=lead.email,
        verified=True,
        paid=lead.is_paid,
        access_token=access_token,
    )
