"""Payment: checkout, the Paddle webhook, and claiming the unlock."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.integrations.paddle_client import (
    UNLOCK_EVENTS,
    PaddleClient,
    PaddleError,
    checkout_url,
    transaction_is_paid,
    transaction_totals,
    verify_signature,
)
from app.services import tokens
from app.services.ratelimit import limit
from app.services.entry import get_or_create_lead, mark_paid, normalise_email
from db.base import get_session
from db.models import Lead

logger = logging.getLogger(__name__)

router = APIRouter(tags=["payment"])

# Marks a transaction this service invented while payments were disabled. Real
# Paddle ids are "txn_...", so the two can never be confused.
OFFLINE_TRANSACTION_PREFIX = "txn_dev_"


# --- checkout -------------------------------------------------------------


class CheckoutRequest(BaseModel):
    email: EmailStr
    name: str | None = None
    company: str | None = None


class CheckoutResponse(BaseModel):
    """Everything the browser needs to open the Paddle overlay.

    There is no server-side redirect in the Paddle flow: we create the
    transaction, the browser opens it with Paddle.js. ``checkout_url`` is only
    populated when the Paddle account has a default payment link configured.
    """

    transaction_id: str | None
    client_token: str
    environment: str
    checkout_url: str | None = None
    amount_cents: int
    currency: str
    already_paid: bool = Field(
        default=False, description="True if this lead has already paid; no charge needed."
    )
    checkout_token: str | None = Field(
        default=None,
        description=(
            "Proves this browser opened this checkout. Required to claim the "
            "result. Never issued for an entitlement that already exists."
        ),
    )
    verification_required: bool = Field(
        default=False,
        description=(
            "This address has already paid. It has to be proven by email "
            "before the interview can be claimed again."
        ),
    )


@router.post(
    "/checkout",
    response_model=CheckoutResponse,
    dependencies=[Depends(limit("checkout", per_hour="rate_limit_checkout_per_hour"))],
)
def create_checkout(
    body: CheckoutRequest,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> CheckoutResponse:
    """Create a Paddle transaction for the one-time interview fee."""
    lead = get_or_create_lead(
        session, email=body.email, name=body.name, company=body.company
    )

    if lead.is_paid:
        # Do not charge twice -- but do not hand the entitlement over either.
        #
        # This used to return the stored ``paddle_transaction_id``, which was
        # enough to claim the interview at /session/claim. Anyone who knew a
        # customer's address could post it here, read the id back, and spend
        # the interview that customer had paid for. The address is typed, not
        # proven, so the only safe answer is to send them to their own inbox.
        return CheckoutResponse(
            transaction_id=None,
            client_token=settings.paddle_client_token,
            environment=settings.paddle_environment,
            amount_cents=lead.amount_paid_cents or settings.interview_fee_cents,
            currency=lead.currency or settings.interview_fee_currency,
            already_paid=True,
            verification_required=True,
        )

    if not settings.payments_enabled:
        # No Paddle, no charge: the fee is waived rather than collected, so the
        # lead is recorded as paying zero. The browser takes the already_paid
        # branch and claims a token against this local transaction id.
        transaction_id = f"{OFFLINE_TRANSACTION_PREFIX}{uuid.uuid4().hex}"
        mark_paid(
            session,
            lead=lead,
            transaction_id=transaction_id,
            customer_id=None,
            amount_cents=0,
            currency=settings.interview_fee_currency,
        )
        logger.warning(
            "payments disabled: waived the fee for lead %s (%s)", lead.id, transaction_id
        )
        return CheckoutResponse(
            transaction_id=transaction_id,
            client_token="",
            environment=settings.paddle_environment,
            amount_cents=0,
            currency=settings.interview_fee_currency,
            already_paid=True,
            checkout_token=_checkout_token(settings, lead, transaction_id),
        )

    try:
        with PaddleClient(settings) as client:
            transaction = client.create_transaction(
                email=str(body.email), lead_id=str(lead.id)
            )
    except PaddleError as exc:
        logger.error("paddle transaction creation failed: %s", exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    transaction_id = transaction.get("id")
    if not transaction_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Paddle returned no transaction id",
        )

    lead.paddle_transaction_id = transaction_id
    session.commit()

    logger.info("paddle transaction %s for lead %s", transaction_id, lead.id)
    return CheckoutResponse(
        transaction_id=str(transaction_id),
        client_token=settings.paddle_client_token,
        environment=settings.paddle_environment,
        checkout_url=checkout_url(transaction),
        amount_cents=settings.interview_fee_cents,
        currency=settings.interview_fee_currency,
        checkout_token=_checkout_token(settings, lead, str(transaction_id)),
    )


def _checkout_token(settings: Settings, lead: Lead, transaction_id: str) -> str:
    """Bind this checkout to the browser that opened it.

    Handed out only alongside a *freshly created* transaction, so holding one
    means having started this checkout -- not merely having guessed whose
    address to type. ``/session/claim`` wants it and the transaction id
    together, and checks that they name the same lead.
    """
    return tokens.issue(
        {"lead_id": str(lead.id), "transaction_id": transaction_id},
        secret=settings.session_token_secret,
        ttl_seconds=settings.checkout_token_ttl_seconds,
        audience=tokens.CHECKOUT,
    )


# --- webhook --------------------------------------------------------------


@router.post("/paddle/webhook", status_code=status.HTTP_200_OK)
async def paddle_webhook(
    request: Request,
    paddle_signature: str | None = Header(default=None, alias="paddle-signature"),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    """Mark the lead paid on payment success, unlocking the full interview."""
    body = await request.body()

    if not settings.paddle_webhook_secret:
        # There is no development escape hatch here:
        # Paddle documents its signing scheme, so an unsigned path would be a
        # hole with no excuse.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="PADDLE_WEBHOOK_SECRET is not configured",
        )

    if not verify_signature(body, paddle_signature, settings.paddle_webhook_secret):
        logger.warning("rejected paddle webhook: signature=%s", bool(paddle_signature))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid Paddle signature"
        )

    try:
        event = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"invalid JSON: {exc}"
        ) from exc
    if not isinstance(event, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="expected a JSON object")

    event_type = str(event.get("event_type") or "")
    if event_type not in UNLOCK_EVENTS:
        logger.info("ignoring paddle event %s", event_type)
        return {"status": "ignored", "event_type": event_type}

    transaction = dict(event.get("data") or {})
    if not transaction_is_paid(transaction):
        logger.info(
            "paddle event %s but status=%s -- not unlocking",
            event_type, transaction.get("status"),
        )
        return {"status": "not_paid", "event_type": event_type}

    lead = _resolve_lead(session, transaction, settings)
    if lead is None:
        logger.error("no lead for paddle transaction %s", transaction.get("id"))
        # 200 so Paddle stops retrying something retrying cannot fix.
        return {"status": "lead_not_found", "event_type": event_type}

    amount_cents, currency = transaction_totals(transaction)
    mark_paid(
        session,
        lead=lead,
        transaction_id=transaction.get("id"),
        customer_id=transaction.get("customer_id"),
        amount_cents=amount_cents,
        currency=currency,
    )

    return {"status": "paid", "event_type": event_type, "lead_id": str(lead.id)}


def _resolve_lead(
    session: Session, transaction: dict, settings: Settings
) -> Lead | None:
    """Find the lead from the transaction. Never from the request body.

    ``custom_data.lead_id`` is what we set when creating the transaction and is
    the reliable path. Paddle sends a ``customer_id`` rather than an email, so
    the email fallback needs a round trip and only exists for transactions that
    were not created by this service (a manual one in the dashboard, say).
    """
    custom_data = transaction.get("custom_data") or {}
    if isinstance(custom_data, dict):
        lead_id = _as_uuid(custom_data.get("lead_id"))
        if lead_id is not None:
            lead = session.get(Lead, lead_id)
            if lead is not None:
                return lead

    transaction_id = transaction.get("id")
    if transaction_id:
        lead = session.scalar(
            select(Lead).where(Lead.paddle_transaction_id == str(transaction_id))
        )
        if lead is not None:
            return lead

    email = normalise_email(
        custom_data.get("email") if isinstance(custom_data, dict) else None
    ) or _customer_email(transaction, settings)
    if email:
        return session.scalar(select(Lead).where(Lead.email == email))
    return None


def _customer_email(transaction: dict, settings: Settings) -> str | None:
    """Last-resort lookup of the buyer's email. Never fatal."""
    customer_id = transaction.get("customer_id")
    if not customer_id:
        return None
    try:
        with PaddleClient(settings) as client:
            return normalise_email(client.get_customer(str(customer_id)).get("email"))
    except PaddleError as exc:
        logger.warning("could not read paddle customer %s: %s", customer_id, exc)
        return None


def _as_uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# --- claiming the unlock --------------------------------------------------


class ClaimRequest(BaseModel):
    transaction_id: str
    checkout_token: str = Field(
        description="From the /checkout that created this transaction."
    )


class ClaimResponse(BaseModel):
    paid: bool
    access_token: str | None = None
    email: str | None = None


@router.post("/session/claim", response_model=ClaimResponse)
def claim_session(
    body: ClaimRequest,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> ClaimResponse:
    """Exchange a completed Paddle transaction for an access token.

    Paddle.js fires ``checkout.completed`` in the browser as soon as the
    payment flow finishes, which can be a moment before Paddle's own backend
    marks the transaction paid. So this re-reads the transaction and reports
    ``paid: false`` if it is not settled yet; the caller retries. The webhook
    stays the source of truth and both paths are idempotent.

    A transaction id alone is not enough to claim: it is a bearer string that
    has been through a browser, a payment overlay and Paddle's own emails. The
    checkout token issued when the transaction was created is what proves the
    caller is the browser that opened it, and the two must name the same lead.
    Someone returning later, on a different device, verifies by email instead
    -- see ``/verify/request``.
    """
    try:
        checkout_claims = tokens.verify(
            body.checkout_token,
            secret=settings.session_token_secret,
            audience=tokens.CHECKOUT,
        )
    except tokens.TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "bad_checkout_token", "message": str(exc)},
        ) from exc

    if str(checkout_claims.get("transaction_id")) != body.transaction_id:
        # The token is ours and unexpired, but it was issued for a different
        # checkout -- so it does not authorise this one.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "bad_checkout_token",
                "message": "This token was issued for a different transaction.",
            },
        )

    if settings.payments_enabled:
        try:
            with PaddleClient(settings) as client:
                transaction = client.get_transaction(body.transaction_id)
        except PaddleError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    else:
        transaction = _offline_transaction(body.transaction_id, settings)

    lead = _resolve_lead(session, transaction, settings)
    if lead is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown transaction")

    # Belt and braces: the token named a lead, and so did the transaction.
    # If Paddle's copy ever disagrees with ours, refuse rather than guess.
    if str(checkout_claims.get("lead_id")) != str(lead.id):
        logger.error(
            "checkout token names lead %s but transaction %s resolves to %s",
            checkout_claims.get("lead_id"), body.transaction_id, lead.id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "bad_checkout_token",
                "message": "This token does not belong to that transaction.",
            },
        )

    if not transaction_is_paid(transaction) and not lead.is_paid:
        return ClaimResponse(paid=False, email=lead.email)

    if not lead.is_paid:
        amount_cents, currency = transaction_totals(transaction)
        mark_paid(
            session,
            lead=lead,
            transaction_id=transaction.get("id"),
            customer_id=transaction.get("customer_id"),
            amount_cents=amount_cents,
            currency=currency,
        )

    token = tokens.issue(
        {"lead_id": str(lead.id), "tier": "full"},
        secret=settings.session_token_secret,
        ttl_seconds=settings.session_token_ttl_seconds,
        audience=tokens.ACCESS,
    )
    return ClaimResponse(paid=True, access_token=token, email=lead.email)


def _offline_transaction(transaction_id: str, settings: Settings) -> dict:
    """Stand in for the Paddle read when payments are disabled.

    Shaped like a settled Paddle transaction so the claim path below -- resolve
    the lead, mark it paid, issue the token -- runs unchanged.
    """
    return {
        "id": transaction_id,
        "status": "completed",
        "details": {
            "totals": {
                "grand_total": "0",
                "currency_code": settings.interview_fee_currency.upper(),
            }
        },
    }


class StatusResponse(BaseModel):
    """The public terms. Identical for every caller."""

    taster_allowance: int
    taster_seconds: int
    full_seconds: int
    fee_cents: int
    currency: str


@router.get("/session/status", response_model=StatusResponse)
def session_status(settings: Settings = Depends(get_settings)) -> StatusResponse:
    """The offer: what a taster is, what a full interview is, what it costs.

    This used to take an ``email`` and answer whether that address was known
    and whether it had paid -- unauthenticated, so anyone could ask it about
    anyone. That is a customer list readable one address at a time, and it
    told an attacker exactly which addresses were worth going after.

    Per-lead state now needs a token and lives at ``/session/me``.
    """
    return StatusResponse(
        taster_allowance=settings.taster_max_per_lead,
        taster_seconds=settings.taster_max_seconds,
        full_seconds=settings.full_max_seconds,
        fee_cents=settings.interview_fee_cents,
        currency=settings.interview_fee_currency,
    )


class MeResponse(StatusResponse):
    email: str | None
    verified: bool
    paid: bool
    taster_used: int
    full_used: int


@router.get("/session/me", response_model=MeResponse)
def session_me(
    access_token: str,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> MeResponse:
    """What the bearer of this token is entitled to. Says nothing about anyone else."""
    from app.services.entry import full_calls_used, is_verified, taster_calls_used

    try:
        claims = tokens.verify(
            access_token, secret=settings.session_token_secret, audience=tokens.ACCESS
        )
    except tokens.TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "bad_token", "message": str(exc)},
        ) from exc

    lead = session.get(Lead, _as_uuid(claims.get("lead_id")))
    if lead is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "bad_token", "message": "token names an unknown lead"},
        )

    return MeResponse(
        taster_allowance=settings.taster_max_per_lead,
        taster_seconds=settings.taster_max_seconds,
        full_seconds=settings.full_max_seconds,
        fee_cents=settings.interview_fee_cents,
        currency=settings.interview_fee_currency,
        email=lead.email,
        verified=is_verified(lead),
        paid=lead.is_paid,
        taster_used=taster_calls_used(session, lead),
        full_used=full_calls_used(session, lead),
    )
