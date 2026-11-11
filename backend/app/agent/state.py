"""Conversation agent state (SPEC section 8).

`IntakeState` is what flows through the graph for one turn. Messages come from the `messages`
table; everything else is persisted between turns in `conversations.agent_state` (`SavedState`).
"""

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

from app.schemas.requirements import REQUIRED_FIELDS

EndReason = Literal["complete", "visitor_left", "turn_limit", "token_limit", "abuse"]
Channel = Literal["text", "voice"]

MAX_TURNS = 20
# SPEC section 15: max 30 messages per conversation, counting both roles (greeting included).
# The agent closes on the reply after which another exchange wouldn't fit (about 14 visitor
# turns), so a conversation never goes past 30.
MAX_MESSAGES = 30
ABUSE_LIMIT = 3


class TurnSignals(BaseModel):
    """What track_slots learned about the latest user turn. Reset every turn."""

    confirmed_summary: bool = False
    wants_to_end: bool = False
    injection: bool = False
    abuse: bool = False


class SavedState(BaseModel):
    """The part of IntakeState that survives between turns."""

    collected: dict[str, Any] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=lambda: list(REQUIRED_FIELDS))
    turn_count: int = 0
    abuse_count: int = 0
    summary_given: bool = False
    refused_email: bool = False
    asked_email_at_end: bool = False
    cost_usd: float = 0.0  # estimated LLM cost of the live conversation so far
    cost_known: bool = True


class IntakeState(TypedDict):
    conversation_id: str
    channel: Channel
    messages: list[dict[str, str]]  # role/content, oldest first
    collected: dict[str, Any]  # running slot values (not the final extraction)
    missing: list[str]  # required fields not yet collected
    turn_count: int
    ended: bool
    end_reason: EndReason | None
    # Beyond the SPEC sketch: bookkeeping for the end-of-conversation rules.
    abuse_count: int
    summary_given: bool
    refused_email: bool
    asked_email_at_end: bool
    signals: dict[str, bool]  # TurnSignals for this turn
    token_limit_hit: bool
    closing: EndReason | None  # set by respond when its reply ends the conversation
    reply: str


def initial_state(
    conversation_id: str, channel: Channel, messages: list[dict[str, str]], saved: SavedState
) -> IntakeState:
    return IntakeState(
        conversation_id=conversation_id,
        channel=channel,
        messages=messages,
        collected=dict(saved.collected),
        missing=list(saved.missing),
        turn_count=saved.turn_count,
        ended=False,
        end_reason=None,
        abuse_count=saved.abuse_count,
        summary_given=saved.summary_given,
        refused_email=saved.refused_email,
        asked_email_at_end=saved.asked_email_at_end,
        signals=TurnSignals().model_dump(),
        token_limit_hit=False,
        closing=None,
        reply="",
    )


def saved_state(state: IntakeState) -> SavedState:
    return SavedState(
        collected=state["collected"],
        missing=state["missing"],
        turn_count=state["turn_count"],
        abuse_count=state["abuse_count"],
        summary_given=state["summary_given"],
        refused_email=state["refused_email"],
        asked_email_at_end=state["asked_email_at_end"],
    )
