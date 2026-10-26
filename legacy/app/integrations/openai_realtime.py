"""OpenAI Realtime client for the voice interview.

Transport and agent definition, nothing else: the conversation itself is driven
by :mod:`app.services.voice`.

Why a server-side socket rather than WebRTC in the browser
----------------------------------------------------------
The browser could talk to OpenAI directly with an ephemeral key, and it would
sound marginally better. It would also put the two things this product depends
on outside our control: the call's duration -- an unpaid taster is capped, and a
cap the client enforces is not a cap -- and the transcript, which decides what
the pipeline scopes and what the operator prices. So the audio goes through us:
the key stays on the server, the clock is ours, and the transcript is recorded
as it is spoken rather than reported afterwards by the page.

Audio on both legs is raw PCM16 mono at 24 kHz, which is what the Realtime API
speaks natively and what an ``AudioContext`` can produce and play without any
resampling of our own.
"""

from __future__ import annotations

import base64
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect as ws_connect

from app.config import Settings

logger = logging.getLogger(__name__)

SAMPLE_RATE = 24_000

# --- server events we act on ---------------------------------------------
SESSION_UPDATED = "session.updated"
ERROR = "error"
SPEECH_STARTED = "input_audio_buffer.speech_started"
SPEECH_STOPPED = "input_audio_buffer.speech_stopped"
INPUT_TRANSCRIPT_DELTA = "conversation.item.input_audio_transcription.delta"
INPUT_TRANSCRIPT_DONE = "conversation.item.input_audio_transcription.completed"
OUTPUT_AUDIO_DELTA = "response.output_audio.delta"
OUTPUT_TRANSCRIPT_DELTA = "response.output_audio_transcript.delta"
OUTPUT_TRANSCRIPT_DONE = "response.output_audio_transcript.done"
FUNCTION_ARGS_DONE = "response.function_call_arguments.done"
RESPONSE_CREATED = "response.created"
RESPONSE_DONE = "response.done"

# Returned when a response is asked for while one is still running. Recoverable:
# the turn is not lost, it just has to wait for the one in flight.
RESPONSE_ALREADY_ACTIVE = "conversation_already_has_active_response"


class RealtimeError(RuntimeError):
    """The Realtime API refused us, or could not be reached."""


# --- the nine things the interview has to come away with ------------------


@dataclass(frozen=True)
class Stage:
    id: str
    label: str
    goal: str


STAGES: tuple[Stage, ...] = (
    Stage("who", "Who they are",
          "role, what their team owns, how close they sit to the pain, who signs off"),
    Stage("problem", "The real problem",
          "the problem underneath the solution they arrived with, told through a "
          "concrete recent incident"),
    Stage("workflow", "Current workflow",
          "how the work runs today step by step: who, in what order, in which "
          "system, and what happens when it goes wrong"),
    Stage("quantify", "The size of it",
          "volume, frequency, time per unit, error rate, headcount, money -- and "
          "the shape of the budget"),
    Stage("outcome", "Desired outcome",
          "the observable state of the world once this works, and how they would "
          "measure it"),
    Stage("constraints", "Constraints",
          "systems and their owners, data and who may see it, compliance, "
          "security, procurement, deadlines and what drives them, who maintains it"),
    Stage("priorities", "Priorities",
          "must-have versus nice-to-have, what ships first, and what is "
          "explicitly out of scope"),
    Stage("assumptions", "Assumptions challenged",
          "an assumption in their thinking said out loud and what they answered"),
    Stage("playback", "Played back",
          "the scope summarised aloud and corrected by them"),
)

STAGE_IDS: tuple[str, ...] = tuple(stage.id for stage in STAGES)
STAGES_BY_ID: dict[str, Stage] = {stage.id: stage for stage in STAGES}


def tool_specs() -> list[dict[str, Any]]:
    """The two tools the interviewer has.

    Both are bookkeeping: they let the agent record what it has established so
    the server can tell it what is still missing, mid-call, while there is
    still time to ask. Neither reaches anything outside this process.
    """
    return [
        {
            "type": "function",
            "name": "note_finding",
            "description": (
                "Record what you have established about one part of the "
                "discovery, as soon as you have a real answer. Call it as you "
                "go, not at the end. The result tells you what is still "
                "missing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "stage": {
                        "type": "string",
                        "enum": [stage.id for stage in STAGES if stage.id != "playback"],
                        "description": "Which part of the discovery this answers.",
                    },
                    "finding": {
                        "type": "string",
                        "description": (
                            "What is now known, in plain prose. Specific: names, "
                            "systems, numbers, order of steps. Not a topic label."
                        ),
                    },
                    "quote": {
                        "type": "string",
                        "description": "Their own words, if a line of it is worth keeping verbatim.",
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["stated", "estimated", "inferred"],
                        "description": (
                            "stated: they said it outright. estimated: their "
                            "rough guess. inferred: your read, not their words."
                        ),
                    },
                },
                "required": ["stage", "finding", "confidence"],
            },
        },
        {
            "type": "function",
            "name": "record_playback",
            "description": (
                "Call this after you have summarised the scope aloud and they "
                "have reacted. Record the corrected version, not your original. "
                "Do not call it for a playback you never said out loud."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "problem": {"type": "string"},
                    "current_workflow": {"type": "string"},
                    "impact": {
                        "type": "string",
                        "description": "The numbers: volume, time, cost, headcount.",
                    },
                    "desired_outcome": {"type": "string"},
                    "must_haves": {"type": "array", "items": {"type": "string"}},
                    "nice_to_haves": {"type": "array", "items": {"type": "string"}},
                    "out_of_scope": {"type": "array", "items": {"type": "string"}},
                    "constraints": {"type": "array", "items": {"type": "string"}},
                    "open_questions": {"type": "array", "items": {"type": "string"}},
                    "confirmed": {
                        "type": "boolean",
                        "description": (
                            "True only if they actually agreed with the summary "
                            "after hearing it. False if they corrected it and you "
                            "have not read the correction back, or if the call "
                            "ended first."
                        ),
                    },
                },
                "required": [
                    "problem", "current_workflow", "impact", "desired_outcome",
                    "must_haves", "confirmed",
                ],
            },
        },
    ]


def session_config(
    instructions: str, settings: Settings, *, minimal: bool = False
) -> dict[str, Any]:
    """The session the agent runs in.

    ``minimal`` drops every optional tuning field and keeps only what the API
    has always accepted. :mod:`app.services.voice` falls back to it if the full
    configuration is rejected, so a renamed tuning knob degrades the call
    instead of ending it.
    """
    session: dict[str, Any] = {
        "type": "realtime",
        "instructions": instructions,
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                "turn_detection": {
                    "type": "semantic_vad",
                    "create_response": True,
                    "interrupt_response": True,
                },
                "transcription": {"model": settings.openai_realtime_transcription_model},
            },
            "output": {
                # The rate is required on both legs, not inferred from the
                # input's -- the API refuses the session without it.
                "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                "voice": settings.openai_realtime_voice,
            },
        },
        "tools": tool_specs(),
        "tool_choice": "auto",
    }

    if minimal:
        return session

    session["output_modalities"] = ["audio"]

    # An interviewer should be the patient one in the room: low eagerness lets
    # a pause run rather than talking into it.
    if settings.openai_realtime_vad_eagerness:
        session["audio"]["input"]["turn_detection"]["eagerness"] = (
            settings.openai_realtime_vad_eagerness
        )
    if settings.openai_realtime_reasoning_effort:
        session["reasoning"] = {"effort": settings.openai_realtime_reasoning_effort}

    return session


# --- transport ------------------------------------------------------------


@asynccontextmanager
async def connect(settings: Settings) -> AsyncIterator[ClientConnection]:
    """Open a Realtime socket. Raises :class:`RealtimeError` if it cannot."""
    if not settings.openai_api_key:
        raise RealtimeError("OPENAI_API_KEY is not set")

    url = f"{settings.openai_realtime_url}?{urlencode({'model': settings.openai_realtime_model})}"
    try:
        async with ws_connect(
            url,
            additional_headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            # Audio deltas are the big frames here; the default 1 MiB cap is
            # generous already, but a long one should never kill a live call.
            max_size=16 * 1024 * 1024,
            open_timeout=20,
            ping_interval=20,
            ping_timeout=20,
        ) as socket:
            logger.info("realtime session open (model=%s)", settings.openai_realtime_model)
            yield socket
    except RealtimeError:
        raise
    except Exception as exc:
        raise RealtimeError(f"could not open a Realtime session: {exc}") from exc


async def send(socket: ClientConnection, event: dict[str, Any]) -> None:
    await socket.send(json.dumps(event))


async def update_session(
    socket: ClientConnection, session: dict[str, Any]
) -> None:
    await send(socket, {"type": "session.update", "session": session})


async def append_audio(socket: ClientConnection, pcm16: bytes) -> None:
    await send(
        socket,
        {
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(pcm16).decode("ascii"),
        },
    )


async def say_note(socket: ClientConnection, note: str) -> None:
    """Put an out-of-band instruction into the conversation.

    No ``response.create`` follows deliberately: the note lands in context and
    is acted on when the model next speaks, so a time warning never cuts across
    the lead mid-sentence.
    """
    await send(
        socket,
        {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "system",
                "content": [{"type": "input_text", "text": note}],
            },
        },
    )


async def send_text(socket: ClientConnection, text: str) -> None:
    """Speak for the lead in text. Used by the page's fallback input.

    Adds the message but does not ask for a reply: turn-taking belongs to
    :mod:`app.services.voice`, which knows whether a response is already
    running. Asking here would sometimes be the second request against one
    response, which the API rejects.
    """
    await send(
        socket,
        {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}],
            },
        },
    )


async def function_output(
    socket: ClientConnection, call_id: str, payload: dict[str, Any]
) -> None:
    await send(
        socket,
        {
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(payload),
            },
        },
    )


async def create_response(socket: ClientConnection) -> None:
    await send(socket, {"type": "response.create"})


async def open_with_greeting(socket: ClientConnection) -> None:
    """Make the agent speak first. Nobody wants to open a call with silence."""
    await send(socket, {"type": "response.create"})
