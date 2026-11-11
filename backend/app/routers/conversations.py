"""Text channel REST + SSE endpoints (SPEC section 11)."""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.background import BackgroundTask

from app.agent import prompts
from app.agent.guardrails import sanitize_user_text
from app.agent.service import (
    ConversationClosed,
    ConversationNotFound,
    EmptyMessage,
    count_recent_conversations,
    end_conversation,
    get_status,
    handle_message,
    start_conversation,
)
from app.config import get_settings
from app.db.models import Channel, ConversationStatus
from app.deps import get_llm, get_sender, get_sessions
from app.llm.client import LLMClient, LLMError
from app.pipeline.notify import EmailSender
from app.pipeline.run import run_pipeline_if_ended
from app.schemas.api import (
    CreateConversationRequest,
    CreateConversationResponse,
    DoneEvent,
    EndConversationResponse,
    ErrorEvent,
    MessageRequest,
    TokenEvent,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])

Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(get_sessions)]
LLM = Annotated[LLMClient, Depends(get_llm)]
Sender = Annotated[EmailSender, Depends(get_sender)]


RATE_LIMIT_MESSAGE = (
    "You've started a few conversations recently. Please try again in a little while, or "
    "reach Muhammad through the site."
)


def hash_ip(request: Request, salt: str) -> str | None:
    """Salted sha256 of the client IP, for rate limiting. The raw IP is never stored.

    Behind Render's proxy, uvicorn's --proxy-headers puts the real client IP in request.client.
    """
    host = request.client.host if request.client else None
    return hashlib.sha256(f"{salt}:{host}".encode()).hexdigest() if host else None


def _sse(event: BaseModel) -> str:
    return f"data: {event.model_dump_json()}\n\n"


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: CreateConversationRequest, request: Request, sessions: Sessions
) -> CreateConversationResponse:
    settings = get_settings()
    ip_hash = hash_ip(request, settings.ip_hash_salt)
    if ip_hash is not None:
        recent = await count_recent_conversations(sessions, ip_hash, timedelta(hours=1))
        if recent >= settings.max_conversations_per_ip_per_hour:
            logger.info("rate limit: %d conversations from one IP hash in the last hour", recent)
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, RATE_LIMIT_MESSAGE)
    conversation_id = await start_conversation(sessions, Channel(body.channel), ip_hash)
    return CreateConversationResponse(conversation_id=conversation_id, greeting=prompts.GREETING)


@router.post("/{conversation_id}/messages")
async def post_message(
    conversation_id: uuid.UUID,
    body: MessageRequest,
    sessions: Sessions,
    llm: LLM,
    sender: Sender,
) -> StreamingResponse:
    try:
        current = await get_status(sessions, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found") from exc
    if current is not ConversationStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "conversation has ended")
    if not sanitize_user_text(body.content):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "message is empty")

    queue: asyncio.Queue[BaseModel | None] = asyncio.Queue()
    first = True

    async def emit(sentence: str) -> None:
        nonlocal first
        await queue.put(TokenEvent(text=sentence if first else " " + sentence))
        first = False

    async def turn() -> None:
        try:
            result = await handle_message(sessions, llm, conversation_id, body.content, emit)
            await queue.put(DoneEvent(ended=result.ended))
        except EmptyMessage:
            await queue.put(ErrorEvent(message="That message was empty."))
            await queue.put(DoneEvent(ended=False))
        except ConversationClosed:
            await queue.put(ErrorEvent(message="This conversation has ended."))
            await queue.put(DoneEvent(ended=True))
        except LLMError:
            logger.exception("LLM failed during turn for %s", conversation_id)
            await queue.put(
                ErrorEvent(message="The assistant is unavailable right now. Please try again.")
            )
            await queue.put(DoneEvent(ended=False))
        finally:
            await queue.put(None)

    async def events() -> AsyncIterator[str]:
        task = asyncio.create_task(turn())
        try:
            while (event := await queue.get()) is not None:
                yield _sse(event)
        finally:
            if not task.done():  # client went away mid-turn: the transaction rolls back
                task.cancel()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        # Runs after the stream closes; starts the post-call pipeline if this turn ended it.
        background=BackgroundTask(
            run_pipeline_if_ended, conversation_id, sessions=sessions, llm=llm, sender=sender
        ),
    )


@router.post("/{conversation_id}/end")
async def end(
    conversation_id: uuid.UUID,
    background: BackgroundTasks,
    sessions: Sessions,
    llm: LLM,
    sender: Sender,
) -> EndConversationResponse:
    try:
        new_status = await end_conversation(sessions, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found") from exc
    background.add_task(
        run_pipeline_if_ended, conversation_id, sessions=sessions, llm=llm, sender=sender
    )
    return EndConversationResponse(status=new_status)
