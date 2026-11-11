"""The live conversation graph (SPEC section 8).

One run of the graph handles one visitor turn:

    START -> guard_input -> track_slots -> respond -> check_end -> END

The reply streams out sentence by sentence through `TurnContext.emit`, each sentence checked by
the output guardrails first. Ending the conversation and starting the post-call pipeline is the
caller's job (see `app.agent.service`); this graph never writes the PRD.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field

from app.agent import prompts
from app.agent.guardrails import (
    InputFlag,
    SentenceSplitter,
    Violation,
    check_sentence,
    classify_input,
)
from app.agent.state import (
    ABUSE_LIMIT,
    MAX_MESSAGES,
    MAX_TURNS,
    EndReason,
    IntakeState,
    TurnSignals,
)
from app.llm.client import (
    ChatMessage,
    LLMClient,
    LLMError,
    ModelRole,
    StructuredOutputError,
    TokenBudget,
    TokenLimitExceeded,
)
from app.schemas.requirements import REQUIRED_FIELDS

logger = logging.getLogger(__name__)

Emit = Callable[[str], Awaitable[None]]

_SAFE_LINES = {
    Violation.PRICE: prompts.SAFE_PRICE,
    Violation.DATE: prompts.SAFE_DATE,
    Violation.HUMAN: prompts.SAFE_HUMAN,
}


@dataclass
class TurnContext:
    llm: LLMClient
    budget: TokenBudget
    emit: Emit
    # Voice barge-in: once this returns True the reply stops after the current sentence and
    # the LLM stream is closed.
    should_stop: Callable[[], bool] = field(default=lambda: False)


def _ctx(config: RunnableConfig) -> TurnContext:
    return cast(TurnContext, config["configurable"]["ctx"])


class SlotUpdate(BaseModel):
    """track_slots output: new facts from the latest user message, plus turn signals."""

    name: str | None = None
    email: str | None = None
    company: str | None = None
    role: str | None = None
    problem_summary: str | None = None
    current_workflow: str | None = None
    target_users: str | None = None
    features: list[str] = Field(default_factory=list)
    integrations: list[str] = Field(default_factory=list)
    budget: str | None = None
    timeline: str | None = None
    refused_email: bool = False
    confirmed_summary: bool = False
    wants_to_end: bool = False


_TEXT_SLOTS = (
    "name",
    "company",
    "role",
    "problem_summary",
    "current_workflow",
    "target_users",
    "timeline",
)


def merge_slots(collected: dict[str, Any], update: SlotUpdate) -> dict[str, Any]:
    merged = dict(collected)
    for key in _TEXT_SLOTS:
        value = getattr(update, key)
        if value and value.strip():
            merged[key] = value.strip()
    if update.email and "@" in update.email:
        merged["email"] = update.email.strip()
    if update.budget and update.budget.strip():
        merged["budget_range"] = update.budget.strip()
    for key in ("features", "integrations"):
        known = list(merged.get(key, []))
        lowered = {k.lower() for k in known}
        known += [v for v in getattr(update, key) if v.strip() and v.lower() not in lowered]
        if known:
            merged[key] = known
    return merged


def missing_fields(collected: dict[str, Any], refused_email: bool) -> list[str]:
    return [
        f for f in REQUIRED_FIELDS if not collected.get(f) and not (f == "email" and refused_email)
    ]


def end_reason(state: IntakeState) -> EndReason | None:
    """Should the reply to this turn close the conversation? Decided before replying."""
    signals = TurnSignals.model_validate(state["signals"])
    if state["token_limit_hit"]:
        return "token_limit"
    if state["abuse_count"] >= ABUSE_LIMIT:
        return "abuse"
    if state["summary_given"] and signals.confirmed_summary:
        return "complete"
    if signals.wants_to_end and ("email" not in state["missing"] or state["asked_email_at_end"]):
        return "visitor_left"
    # Close now if, after this reply (+1), another visitor/assistant pair (+2) wouldn't fit.
    if state["turn_count"] >= MAX_TURNS or len(state["messages"]) + 3 > MAX_MESSAGES:
        return "turn_limit"
    return None


# --- nodes --------------------------------------------------------------------------------


async def guard_input(state: IntakeState) -> dict[str, Any]:
    flag = classify_input(state["messages"][-1]["content"])
    if flag is not InputFlag.OK:
        logger.info("guard_input flagged %s in %s", flag.value, state["conversation_id"])
    signals = TurnSignals(injection=flag is InputFlag.INJECTION, abuse=flag is InputFlag.ABUSE)
    return {
        "turn_count": state["turn_count"] + 1,
        "abuse_count": state["abuse_count"] + (flag is InputFlag.ABUSE),
        "signals": signals.model_dump(),
    }


async def track_slots(state: IntakeState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    signals = TurnSignals.model_validate(state["signals"])
    if signals.abuse:
        return {}
    messages = state["messages"]
    last_assistant = next(
        (m["content"] for m in reversed(messages[:-1]) if m["role"] == "assistant"), ""
    )
    prompt: list[ChatMessage] = [
        {"role": "system", "content": prompts.TRACK_SLOTS_SYSTEM},
        {
            "role": "user",
            "content": prompts.TRACK_SLOTS_USER.format(
                collected=json.dumps(state["collected"]),
                assistant=last_assistant,
                user=messages[-1]["content"],
            ),
        },
    ]
    try:
        update = await ctx.llm.structured(
            ModelRole.CHAT, prompt, SlotUpdate, budget=ctx.budget, temperature=0
        )
    except TokenLimitExceeded:
        return {"token_limit_hit": True}
    except StructuredOutputError as exc:
        # A missed slot update just means the agent may ask again; don't fail the turn.
        logger.warning("track_slots output invalid, skipping update: %s", exc)
        update = SlotUpdate()

    collected = merge_slots(state["collected"], update)
    refused_email = state["refused_email"] or (update.refused_email and "email" not in collected)
    signals.confirmed_summary = update.confirmed_summary
    signals.wants_to_end = update.wants_to_end
    return {
        "collected": collected,
        "missing": missing_fields(collected, refused_email),
        "refused_email": refused_email,
        "signals": signals.model_dump(),
    }


def _system_prompt(state: IntakeState, instruction: str) -> str:
    missing = "\n".join(f"- {prompts.FIELD_LABELS[f]}" for f in state["missing"])
    system = prompts.CONVERSATION_SYSTEM.format(
        missing_fields=missing or prompts.NO_FIELDS_MISSING,
        collected=json.dumps(state["collected"], ensure_ascii=False) or "{}",
        channel=state["channel"],
    )
    signals = TurnSignals.model_validate(state["signals"])
    notes = [prompts.NOTE_INJECTION] if signals.injection else []
    notes += [prompts.NOTE_ABUSE] if signals.abuse else []
    return "\n\n".join([system, *notes, instruction])


async def _stream_reply(state: IntakeState, ctx: TurnContext, instruction: str) -> str:
    visitor_text = " ".join(m["content"] for m in state["messages"] if m["role"] == "user")
    prompt: list[ChatMessage] = [
        {"role": "system", "content": _system_prompt(state, instruction)},
        *({"role": m["role"], "content": m["content"]} for m in state["messages"]),
    ]
    splitter = SentenceSplitter()
    spoken: list[str] = []
    used_safe: set[Violation] = set()

    async def say(sentence: str) -> None:
        violation = check_sentence(sentence, visitor_text)
        if violation is not None:
            logger.warning(
                "guardrail %s replaced a sentence in %s", violation.value, state["conversation_id"]
            )
            if violation in used_safe:
                return
            used_safe.add(violation)
            sentence = _SAFE_LINES[violation]
        spoken.append(sentence)
        await ctx.emit(sentence)

    async for delta in ctx.llm.stream(ModelRole.CHAT, prompt, budget=ctx.budget, temperature=0.4):
        for sentence in splitter.feed(delta):
            await say(sentence)
        if ctx.should_stop():
            # Leaving the loop closes the stream, which cancels the LLM request.
            return " ".join(spoken)
    for sentence in splitter.flush():
        await say(sentence)
    return " ".join(spoken)


async def respond(state: IntakeState, config: RunnableConfig) -> dict[str, Any]:
    ctx = _ctx(config)
    closing = end_reason(state)
    update: dict[str, Any] = {"closing": closing}

    canned = {"token_limit": prompts.TOKEN_LIMIT_CLOSING, "abuse": prompts.ABUSE_CLOSING}
    if closing in canned:
        reply = canned[closing]
        await ctx.emit(reply)
    else:
        if closing is not None:
            email_line = (
                prompts.CLOSING_WITHOUT_EMAIL
                if "email" not in state["collected"]
                else prompts.CLOSING_WITH_EMAIL
            )
            instruction = prompts.INSTRUCTION_CLOSING.format(email_line=email_line)
        elif TurnSignals.model_validate(state["signals"]).wants_to_end:
            # Leaving without an email: ask once (SPEC 8: always collect email before ending).
            instruction = prompts.INSTRUCTION_LAST_CHANCE_EMAIL
            update["asked_email_at_end"] = True
        elif not state["missing"]:
            instruction = prompts.INSTRUCTION_SUMMARY
            update["summary_given"] = True
        else:
            instruction = prompts.INSTRUCTION_ASK
        try:
            reply = await _stream_reply(state, ctx, instruction)
        except TokenLimitExceeded:
            reply = prompts.TOKEN_LIMIT_CLOSING
            update = {"closing": "token_limit", "token_limit_hit": True}
            await ctx.emit(reply)
        if not reply:
            reply = prompts.FALLBACK_REPLY
            await ctx.emit(reply)

    update["reply"] = reply
    update["messages"] = [*state["messages"], {"role": "assistant", "content": reply}]
    return update


async def check_end(state: IntakeState) -> dict[str, Any]:
    reason = state["closing"]
    return {"ended": reason is not None, "end_reason": reason}


def build_graph() -> CompiledStateGraph[IntakeState, Any, IntakeState, IntakeState]:
    graph = StateGraph(IntakeState)
    graph.add_node("guard_input", guard_input)
    graph.add_node("track_slots", track_slots)
    graph.add_node("respond", respond)
    graph.add_node("check_end", check_end)
    graph.add_edge(START, "guard_input")
    graph.add_edge("guard_input", "track_slots")
    graph.add_edge("track_slots", "respond")
    graph.add_edge("respond", "check_end")
    graph.add_edge("check_end", END)
    return graph.compile()


GRAPH = build_graph()


async def run_turn(state: IntakeState, ctx: TurnContext) -> IntakeState:
    """Run one visitor turn. `state["messages"]` must already end with the user's message."""
    result = await GRAPH.ainvoke(state, config={"configurable": {"ctx": ctx}})
    return cast(IntakeState, result)


__all__ = ["Emit", "LLMError", "TurnContext", "build_graph", "run_turn"]
