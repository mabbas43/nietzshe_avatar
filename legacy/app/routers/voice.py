"""Voice interview endpoints.

``POST /voice/session`` books the call: it runs the same entry gate the video
room does, records the interview row up front so the taster quota has something
to count, and returns a short-lived ticket.

``WS /voice/stream?ticket=...`` is the call itself. Audio goes up as binary
frames and comes back as binary frames; everything else -- transcript, stage
coverage, the closing summary -- is JSON. The OpenAI key never leaves the
server, and the clock that ends the call is ours.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    WebSocket,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.integrations import openai_realtime as realtime
from app.services import callclaim, tokens
from app.services.entry import (
    FULL,
    TASTER,
    GateError,
    get_or_create_lead,
    record_conversation,
    resolve_policy,
)
from app.services.ratelimit import limit
from app.services.voice import VoiceInterview, lead_context
from db.base import SessionLocal, get_session
from db.models import Interview, Lead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])

WS_PATH = "/voice/stream"
# A ticket only has to survive the walk from the booking response to the socket
# opening, which is a click and a microphone permission prompt.
TICKET_TTL_SECONDS = 300

# One live call per interview row lives in Postgres -- see
# app/services/callclaim.py. The ticket is bearer-shaped, so without that claim
# two tabs could share it and both would bill; and an in-process set could only
# ever enforce it one worker at a time.


class StageInfo(BaseModel):
    id: str
    label: str


class SessionRequest(BaseModel):
    email: str | None = Field(
        default=None, description="Identifies the lead. Required without a token."
    )
    name: str | None = None
    company: str | None = None
    access_token: str | None = Field(
        default=None,
        description="Token from POST /session/claim. Presenting it asks for a full call.",
    )


class SessionResponse(BaseModel):
    interview_id: str
    session_id: str
    tier: str
    max_duration_seconds: int
    ticket: str
    ws_path: str
    sample_rate: int
    model: str
    stages: list[StageInfo]


@router.post(
    "/session",
    response_model=SessionResponse,
    dependencies=[
        Depends(limit("conversation", per_hour="rate_limit_conversation_per_hour"))
    ],
)
def create_voice_session(
    body: SessionRequest | None = None,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> SessionResponse:
    """Book a voice interview and hand back the ticket that opens the socket."""
    if not settings.voice_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "voice_disabled", "message": "The voice interview is switched off."},
        )
    if not settings.openai_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "voice_unconfigured",
                "message": "The voice interview is not configured on this server.",
            },
        )

    body = body or SessionRequest()

    try:
        lead = _resolve_lead(session, body, settings)
        policy = resolve_policy(
            session, lead, settings,
            requested_tier=FULL if body.access_token else None,
        )
    except GateError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc

    conversation_id = f"voice_{uuid.uuid4().hex}"
    interview = record_conversation(
        session,
        lead=lead,
        policy=policy,
        conversation_id=conversation_id,
        conversation_url=f"{settings.public_base_url.rstrip('/')}/voice",
        channel="voice",
    )

    try:
        ticket = tokens.issue(
            {"interview_id": str(interview.id), "lead_id": str(lead.id), "tier": policy.tier},
            secret=settings.session_token_secret,
            ttl_seconds=TICKET_TTL_SECONDS,
            audience=tokens.TICKET,
        )
    except tokens.TokenError as exc:
        # The row is already written; leaving it is correct, because the lead
        # has not had a call and the operator should see the attempt.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "unconfigured", "message": str(exc)},
        ) from exc

    return SessionResponse(
        interview_id=str(interview.id),
        session_id=conversation_id,
        tier=policy.tier,
        max_duration_seconds=policy.max_seconds,
        ticket=ticket,
        ws_path=WS_PATH,
        sample_rate=realtime.SAMPLE_RATE,
        model=settings.openai_realtime_model,
        stages=[StageInfo(id=s.id, label=s.label) for s in realtime.STAGES],
    )


def _resolve_lead(session: Session, body: SessionRequest, settings: Settings) -> Lead:
    """Identify the lead. A signed token wins; an email is enough for a taster."""
    if body.access_token:
        try:
            claims = tokens.verify(
                body.access_token,
                secret=settings.session_token_secret,
                audience=tokens.ACCESS,
            )
        except tokens.TokenError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "bad_token", "message": str(exc)},
            ) from exc

        lead = session.get(Lead, uuid.UUID(str(claims.get("lead_id"))))
        if lead is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "bad_token", "message": "token names an unknown lead"},
            )
        return lead

    return get_or_create_lead(
        session, email=body.email, name=body.name, company=body.company
    )


# --- the call -------------------------------------------------------------


@router.websocket("/stream")
async def voice_stream(websocket: WebSocket, ticket: str = "") -> None:
    """Relay one call. Closes with a policy-violation code if the ticket is bad.

    A WebSocket cannot answer with a status code the browser can read, so
    refusals close with 1008 and a reason string; the page shows that.
    """
    settings = get_settings()

    if not settings.voice_enabled:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION,
                              reason="The voice interview is switched off.")
        return

    try:
        claims = tokens.verify(
            ticket, secret=settings.session_token_secret, audience=tokens.TICKET
        )
    except tokens.TokenError as exc:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=str(exc))
        return

    try:
        interview_id = uuid.UUID(str(claims.get("interview_id")))
    except ValueError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="bad ticket")
        return

    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        if interview is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION,
                                  reason="unknown interview")
            return
        if interview.status != "created":
            # The row moves past ``created`` the moment a call finishes, so this
            # is a ticket being replayed after its call.
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION,
                                  reason="this interview has already been held")
            return

        lead = interview.lead
        context = lead_context(
            lead.name if lead else None,
            lead.company if lead else None,
            lead.email if lead else None,
        )
        tier = interview.tier
        max_seconds = interview.max_duration_seconds or (
            settings.taster_max_seconds if tier == TASTER else settings.full_max_seconds
        )
        conversation_id = interview.conversation_id
    finally:
        session.close()

    # Claimed before the socket is accepted, so a refused call never gets as far
    # as opening a relay to OpenAI.
    claim_session = SessionLocal()
    try:
        callclaim.acquire(claim_session, interview_id)
    except callclaim.CallInProgress as exc:
        logger.warning("voice %s: refused, %s", interview_id, exc)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION,
                              reason="this call is already open in another tab")
        return
    except Exception:
        # A claim we cannot take is not a call we should run: without it two
        # workers would relay the same interview and both would bill.
        logger.exception("voice %s: could not claim the call", interview_id)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION,
                              reason="The service is briefly unavailable. Try again.")
        return
    finally:
        claim_session.close()

    await websocket.accept()
    logger.info("voice %s: call opened (%s, cap %ds)", interview_id, tier, max_seconds)

    try:
        await VoiceInterview(
            client=websocket,
            settings=settings,
            interview_id=interview_id,
            conversation_id=conversation_id,
            tier=tier,
            max_seconds=max_seconds,
            lead_context=context,
        ).run()
    finally:
        release_session = SessionLocal()
        try:
            callclaim.release(release_session, interview_id)
        except Exception:
            # Not worth failing the call over: the heartbeat has stopped, so the
            # claim goes stale on its own and the interview is reachable again.
            logger.warning(
                "voice %s: could not release the call claim; it will go stale",
                interview_id, exc_info=True,
            )
        finally:
            release_session.close()
