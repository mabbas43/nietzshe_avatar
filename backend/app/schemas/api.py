"""Request/response models for the REST API (SPEC section 11)."""

import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.db.models import ConversationStatus

MAX_MESSAGE_CHARS = 2000


class CreateConversationRequest(BaseModel):
    channel: Literal["text", "voice"] = "text"


class CreateConversationResponse(BaseModel):
    conversation_id: uuid.UUID
    greeting: str


class MessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class EndConversationResponse(BaseModel):
    status: ConversationStatus


class TokenEvent(BaseModel):
    type: Literal["token"] = "token"
    text: str


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str


class DoneEvent(BaseModel):
    type: Literal["done"] = "done"
    ended: bool
