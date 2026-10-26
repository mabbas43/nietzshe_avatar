"""The voice interview: one call, from first hello to a stored transcript.

The browser holds a WebSocket to us; we hold one to OpenAI. This module sits
between them. It relays audio both ways, keeps the transcript as it is spoken,
tracks which of the nine discovery stages the agent has actually covered, ends
the call when the tier's clock runs out, and hands the finished transcript to
the same pipeline the video interview uses.

Nothing analytical happens while the call is live. The agent has two tools and
both are bookkeeping -- LangGraph, MCP and the rate card only wake up once the
call is over.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.config import Settings
from app.integrations import openai_realtime as realtime
from app.services import callclaim
from app.services.interviews import DuplicateInterview, process_interview, record_interview
from db.base import SessionLocal
from graph.prompts import render

logger = logging.getLogger(__name__)

# How long to wait for the session configuration to be acknowledged before
# giving up on the call.
CONFIGURE_TIMEOUT = 20.0

# A response can come back "failed" -- most often the account's realtime
# tokens-per-minute ceiling, which a long interview will touch. The API clears
# that in well under a second, but the turn is gone: unless it is asked for
# again the agent simply stops talking and the discovery ends there.
RESPONSE_RETRY_LIMIT = 4
RESPONSE_RETRY_BACKOFF = 0.75


@dataclass
class Utterance:
    role: str  # "user" | "assistant"
    text: str = ""
    # Monotonic time of the *first* fragment. Transcription of what the lead
    # said can land after the reply that followed it, so turns are ordered by
    # when the utterance began, not by when its text arrived.
    at: float = field(default_factory=time.monotonic)


@dataclass
class Finding:
    stage: str
    finding: str
    confidence: str
    quote: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out = {"stage": self.stage, "finding": self.finding, "confidence": self.confidence}
        if self.quote:
            out["quote"] = self.quote
        return out


class VoiceInterview:
    """One live voice call.

    Owns both sockets for the duration and is single-use: construct, ``run``,
    discard.
    """

    def __init__(
        self,
        *,
        client: WebSocket,
        settings: Settings,
        interview_id: uuid.UUID,
        conversation_id: str,
        tier: str,
        max_seconds: int,
        lead_context: str,
    ) -> None:
        self.client = client
        self.settings = settings
        self.interview_id = interview_id
        self.conversation_id = conversation_id
        self.tier = tier
        self.max_seconds = max_seconds
        self.lead_context = lead_context

        self.started_at = time.monotonic()
        self.reason = "ended"

        self._items: dict[str, Utterance] = {}
        self._findings: list[Finding] = []
        self._playback: dict[str, Any] | None = None
        # stage id -> how well it is covered. "" is never stored; a stage the
        # agent has only inferred is not the same as one they told us, and the
        # checklist must not claim otherwise.
        self._covered: dict[str, str] = {}

        # Turn-taking. The API allows exactly one response at a time, and the
        # agent routinely puts several tool calls in a single response -- so a
        # response.create per tool call is one request too many, and the extras
        # come back as conversation_already_has_active_response. Track whether
        # one is running and, if so, remember that a turn is owed instead.
        self._response_active = False
        self._response_owed = False
        # Consecutive failed responses, reset by the first one that completes.
        self._failed_responses = 0

    # -- lifecycle ---------------------------------------------------------

    async def run(self) -> None:
        """Run the call to its end. Never raises past the finalisation."""
        try:
            async with realtime.connect(self.settings) as model:
                await self._configure(model)
                await self._send({
                    "type": "ready",
                    "interview_id": str(self.interview_id),
                    "tier": self.tier,
                    "max_seconds": self.max_seconds,
                    "stages": [
                        {"id": s.id, "label": s.label} for s in realtime.STAGES
                    ],
                })
                # The agent speaks first: a silent room reads as a broken one.
                self._response_active = True
                await realtime.open_with_greeting(model)

                tasks = [
                    asyncio.create_task(self._pump_client(model), name="voice-client"),
                    asyncio.create_task(self._pump_model(model), name="voice-model"),
                    asyncio.create_task(self._clock(model), name="voice-clock"),
                    asyncio.create_task(self._heartbeat(), name="voice-heartbeat"),
                ]
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    if task.exception() is not None:
                        logger.warning(
                            "voice %s: %s ended with %r",
                            self.interview_id, task.get_name(), task.exception(),
                        )
        except realtime.RealtimeError as exc:
            logger.error("voice %s: %s", self.interview_id, exc)
            self.reason = "error"
            await self._send({"type": "error", "message": str(exc)})
        except Exception:
            logger.exception("voice %s failed", self.interview_id)
            self.reason = "error"
            await self._send({"type": "error", "message": "The call ended unexpectedly."})
        finally:
            interview_status = await asyncio.to_thread(self._finalise)
            await self._send({
                "type": "closed",
                "reason": self.reason,
                "interview_id": str(self.interview_id),
                "status": interview_status,
                "seconds": int(time.monotonic() - self.started_at),
                "coverage": self._coverage(),
            })
            await self._close_client()

    async def _configure(self, model: realtime.ClientConnection) -> None:
        """Apply the session configuration, and survive a rejected field.

        The tuning fields (reasoning effort, VAD eagerness) are the ones most
        likely to be renamed under us. If the API refuses the configuration we
        retry once with only the fields the transport cannot work without --
        a duller interviewer beats a dead call.
        """
        instructions = self._instructions()
        await realtime.update_session(
            model, realtime.session_config(instructions, self.settings)
        )

        retried = False
        deadline = time.monotonic() + CONFIGURE_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise realtime.RealtimeError("the Realtime session was never acknowledged")

            raw = await asyncio.wait_for(model.recv(), timeout=remaining)
            event = _decode(raw)
            kind = event.get("type")

            if kind == realtime.SESSION_UPDATED:
                logger.info(
                    "voice %s configured (model=%s, voice=%s, %s)",
                    self.interview_id,
                    self.settings.openai_realtime_model,
                    self.settings.openai_realtime_voice,
                    "reduced" if retried else "full",
                )
                return

            if kind == realtime.ERROR:
                detail = event.get("error", {})
                if retried:
                    raise realtime.RealtimeError(
                        f"Realtime rejected the session: {detail.get('message') or detail}"
                    )
                logger.warning(
                    "voice %s: session rejected (%s); retrying without tuning fields",
                    self.interview_id, detail.get("message") or detail,
                )
                retried = True
                await realtime.update_session(
                    model,
                    realtime.session_config(instructions, self.settings, minimal=True),
                )

    def _instructions(self) -> str:
        minutes = max(1, self.max_seconds // 60)
        if self.tier == "taster":
            tier_note = (
                "This is a short taster call, so you cannot cover everything. "
                "Get who they are, the real problem, one number that sizes it, "
                "and then play back what you have. Say up front that it is a "
                "short first conversation."
            )
        else:
            tier_note = (
                "That is the full conversation, so there is no need to rush. "
                "Go deep, but keep enough back for the playback at the end."
            )
        return render(
            "voice_interviewer",
            minutes=minutes,
            tier_note=tier_note,
            lead_context=self.lead_context,
        )

    # -- browser -> model --------------------------------------------------

    async def _pump_client(self, model: realtime.ClientConnection) -> None:
        while True:
            try:
                message = await self.client.receive()
            except (WebSocketDisconnect, RuntimeError):
                self.reason = "disconnected"
                return

            kind = message.get("type")
            if kind == "websocket.disconnect":
                self.reason = "disconnected"
                return

            if (audio := message.get("bytes")) is not None:
                await realtime.append_audio(model, audio)
                continue

            text = message.get("text")
            if not text:
                continue

            event = _decode(text)
            action = event.get("type")
            if action == "end":
                self.reason = "ended"
                return
            if action == "text":
                said = str(event.get("text") or "").strip()
                if said:
                    await realtime.send_text(model, said)
                    await self._request_response(model)
                    # Typed input is never transcribed -- there is no audio --
                    # so it has to be put into the transcript here or the
                    # pipeline would only ever see the agent's half of it.
                    await self._record_typed(said)
            # Anything else is a keepalive or a client we do not know; ignore.

    # -- model -> browser --------------------------------------------------

    async def _pump_model(self, model: realtime.ClientConnection) -> None:
        async for raw in model:
            event = _decode(raw)
            kind = event.get("type")

            if kind == realtime.OUTPUT_AUDIO_DELTA:
                # Straight through as binary: base64 is for the API's benefit,
                # not the browser's.
                await self.client.send_bytes(_b64d(event.get("delta")))

            elif kind == realtime.SPEECH_STARTED:
                # The lead has started talking over the agent. The browser has
                # audio queued that is now stale, so tell it to drop it.
                await self._send({"type": "speech_started"})

            elif kind == realtime.INPUT_TRANSCRIPT_DELTA:
                await self._transcript_delta(event, "user")

            elif kind == realtime.INPUT_TRANSCRIPT_DONE:
                await self._transcript_done(event, "user")

            elif kind == realtime.OUTPUT_TRANSCRIPT_DELTA:
                await self._transcript_delta(event, "assistant")

            elif kind == realtime.OUTPUT_TRANSCRIPT_DONE:
                await self._transcript_done(event, "assistant")

            elif kind == realtime.FUNCTION_ARGS_DONE:
                await self._handle_tool_call(model, event)

            elif kind == realtime.RESPONSE_CREATED:
                self._response_active = True

            elif kind == realtime.RESPONSE_DONE:
                self._response_active = False
                response = event.get("response") or {}
                if response.get("status") == "failed":
                    await self._retry_failed_response(model, response)
                    continue
                self._failed_responses = 0
                if self._response_owed:
                    self._response_owed = False
                    await self._request_response(model)

            elif kind == realtime.ERROR:
                detail = event.get("error", {})
                if detail.get("code") == realtime.RESPONSE_ALREADY_ACTIVE:
                    # We asked a beat too early. The turn is still owed -- drop
                    # it here and the agent simply stops talking mid-interview,
                    # which is indistinguishable from a broken call.
                    logger.info(
                        "voice %s: response already running; deferring the turn",
                        self.interview_id,
                    )
                    self._response_active = True
                    self._response_owed = True
                    continue
                logger.warning("voice %s: realtime error %s", self.interview_id, detail)

        self.reason = "model_closed" if self.reason == "ended" else self.reason

    async def _record_typed(self, text: str) -> None:
        item_id = f"typed_{len(self._items)}_{int(time.monotonic() * 1000)}"
        self._items[item_id] = Utterance(role="user", text=text)
        await self._send({
            "type": "transcript",
            "id": item_id,
            "role": "user",
            "text": text,
            "final": True,
        })

    async def _transcript_delta(self, event: dict[str, Any], role: str) -> None:
        item_id = str(event.get("item_id") or "")
        delta = str(event.get("delta") or "")
        if not item_id or not delta:
            return
        utterance = self._items.setdefault(item_id, Utterance(role=role))
        utterance.text += delta
        await self._send({
            "type": "transcript",
            "id": item_id,
            "role": role,
            "text": utterance.text,
            "final": False,
        })

    async def _transcript_done(self, event: dict[str, Any], role: str) -> None:
        item_id = str(event.get("item_id") or "")
        text = str(event.get("transcript") or "").strip()
        if not item_id:
            return
        utterance = self._items.setdefault(item_id, Utterance(role=role))
        # The completed event carries the whole utterance, and it supersedes
        # the deltas -- transcription revises itself as more audio arrives.
        if text:
            utterance.text = text
        if not utterance.text.strip():
            self._items.pop(item_id, None)
            return
        await self._send({
            "type": "transcript",
            "id": item_id,
            "role": role,
            "text": utterance.text,
            "final": True,
        })

    # -- tools -------------------------------------------------------------

    async def _handle_tool_call(
        self, model: realtime.ClientConnection, event: dict[str, Any]
    ) -> None:
        name = str(event.get("name") or "")
        call_id = str(event.get("call_id") or "")
        try:
            arguments = json.loads(event.get("arguments") or "{}")
        except json.JSONDecodeError:
            arguments = {}

        if name == "note_finding":
            result = self._note_finding(arguments)
        elif name == "record_playback":
            result = self._record_playback(arguments)
        else:
            result = {"error": f"unknown tool {name!r}"}

        await realtime.function_output(model, call_id, result)
        # The model's turn ended on the tool call, so it needs a new response
        # to carry on talking -- once whatever is running has finished.
        await self._request_response(model)
        await self._send({"type": "coverage", "stages": self._coverage()})

    async def _request_response(self, model: realtime.ClientConnection) -> None:
        """Ask the agent to speak, or note that it owes us a turn.

        Several tool calls can land inside one response. Each wants a reply
        afterwards, but only one is needed and only one is allowed -- so the
        first defers and the rest collapse into it, and ``response.done``
        releases exactly one new turn.

        The flag is raised here rather than on ``response.created``, because the
        server takes a moment to echo that back and a second caller arriving
        inside that window would otherwise see an idle conversation and ask
        again. ``response.done`` lowers it, and the API sends one for a failed
        response too, so a refusal cannot leave the agent permanently mute.
        """
        if self._response_active:
            self._response_owed = True
            return
        self._response_active = True
        await realtime.create_response(model)

    async def _retry_failed_response(
        self, model: realtime.ClientConnection, response: dict[str, Any]
    ) -> None:
        """Ask again for a turn the API failed to produce.

        A failed response is silence: the agent has said nothing and is not
        going to, so without this the interview ends wherever it happened to
        be, with the lead listening to a dead line. The usual cause is the
        account's realtime tokens-per-minute limit, which says so in
        ``status_details`` and clears in a moment.
        """
        error = (response.get("status_details") or {}).get("error") or {}
        self._failed_responses += 1
        self._response_owed = False

        if self._failed_responses > RESPONSE_RETRY_LIMIT:
            logger.error(
                "voice %s: %d consecutive failed responses, giving up (%s)",
                self.interview_id, self._failed_responses,
                error.get("message") or error.get("code") or "no detail",
            )
            await self._send({
                "type": "error",
                "message": "The interviewer stopped responding. What was said so "
                           "far has been kept.",
            })
            return

        delay = RESPONSE_RETRY_BACKOFF * self._failed_responses
        logger.warning(
            "voice %s: response failed (%s); asking again in %.1fs (attempt %d)",
            self.interview_id, error.get("code") or "unknown", delay,
            self._failed_responses,
        )
        await self._send({"type": "notice", "message": "One moment…"})
        await asyncio.sleep(delay)
        await self._request_response(model)

    def _note_finding(self, arguments: dict[str, Any]) -> dict[str, Any]:
        stage = str(arguments.get("stage") or "")
        finding = str(arguments.get("finding") or "").strip()
        if stage not in realtime.STAGES_BY_ID or stage == "playback":
            return {"error": f"unknown stage {stage!r}", "stages": list(realtime.STAGE_IDS)}
        if not finding:
            return {"error": "finding was empty; say what is actually known"}

        confidence = str(arguments.get("confidence") or "stated")
        self._findings.append(
            Finding(
                stage=stage,
                finding=finding,
                confidence=confidence,
                quote=(str(arguments.get("quote")).strip() or None)
                if arguments.get("quote") else None,
            )
        )
        # A stated answer replaces an inferred one, never the other way round.
        if confidence != "inferred" or stage not in self._covered:
            self._covered[stage] = confidence
        logger.info("voice %s: %s covered (%s)", self.interview_id, stage, confidence)

        missing = [
            s for s in realtime.STAGE_IDS
            if s not in self._covered and s != "playback"
        ]
        thin = [s for s, how in self._covered.items() if how == "inferred"]
        return {
            "recorded": stage,
            "still_missing": [
                {"stage": s, "goal": realtime.STAGES_BY_ID[s].goal} for s in missing
            ],
            "only_inferred": thin,
            "time_left": self._time_left(),
            "next": (
                "Nothing left to open up. Play the scope back and let them correct it."
                if not missing
                else "Keep going. Do not read this list out loud."
            ),
        }

    def _record_playback(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._playback = {
            key: arguments.get(key)
            for key in (
                "problem", "current_workflow", "impact", "desired_outcome",
                "must_haves", "nice_to_haves", "out_of_scope", "constraints",
                "open_questions", "confirmed",
            )
            if arguments.get(key) is not None
        }
        self._covered["playback"] = (
            "confirmed" if self._playback.get("confirmed") else "unconfirmed"
        )
        logger.info(
            "voice %s: playback recorded (confirmed=%s)",
            self.interview_id, self._playback.get("confirmed"),
        )
        return {
            "recorded": "playback",
            "time_left": self._time_left(),
            "next": (
                "Tell them what happens next -- write-up, Abbas reviews it, a "
                "range within a couple of days -- and close warmly. Still no "
                "numbers."
            ),
        }

    # -- the clock ---------------------------------------------------------

    async def _clock(self, model: realtime.ClientConnection) -> None:
        """End the call at the tier's cap, with a warning first.

        This is the enforcement point for the taster allowance. It is here, on
        the server, because the browser is not a party we can trust with it.
        """
        warn_at = max(
            self.max_seconds // 2,
            self.max_seconds - min(self.settings.voice_wrap_up_seconds, self.max_seconds // 3),
        )

        await asyncio.sleep(warn_at)
        missing = [s for s in realtime.STAGE_IDS if s not in self._covered]
        await realtime.say_note(
            model,
            f"Time check: {self._time_left()} left, and the call ends "
            f"automatically at zero. Still missing: "
            f"{', '.join(missing) if missing else 'nothing'}. Stop opening new "
            "ground, ask about what is missing if there is time, and get to the "
            "playback. Do not record findings for anything they have not "
            "actually told you -- a gap left honestly open is worth more than a "
            "guess recorded as an answer.",
        )
        await self._send({"type": "notice", "message": "Wrapping up soon."})

        await asyncio.sleep(max(0, self.max_seconds - warn_at))
        self.reason = "cap"
        logger.info("voice %s hit its %ds cap", self.interview_id, self.max_seconds)

    async def _heartbeat(self) -> None:
        """Keep saying we are still running this call.

        The claim in Postgres goes stale on its own if the holder stops saying
        so, which is what lets a crashed worker's interview be re-entered
        instead of being locked away. The other side of that bargain is this
        loop: stop refreshing during a live call and another tab becomes able
        to take it over.

        A failed refresh is logged and retried rather than ending the call. One
        missed beat is well inside the stale threshold, and dropping a real
        conversation because of a slow query would be the worse outcome.
        """
        while True:
            await asyncio.sleep(callclaim.HEARTBEAT_SECONDS)
            try:
                held = await asyncio.to_thread(self._beat)
            except Exception:
                logger.warning(
                    "voice %s: heartbeat failed; will try again",
                    self.interview_id, exc_info=True,
                )
                continue

            if not held:
                # Someone else now holds the claim, which means this call was
                # judged abandoned. Two relays on one interview is exactly what
                # the claim exists to prevent, so this one stands down.
                logger.error(
                    "voice %s: lost the call claim to another process; ending",
                    self.interview_id,
                )
                self.reason = "claim_lost"
                return

    def _beat(self) -> bool:
        session = SessionLocal()
        try:
            return callclaim.beat(session, self.interview_id)
        finally:
            session.close()

    def _time_left(self) -> str:
        """How long is left, phrased the way a person would say it."""
        left = max(0, int(self.max_seconds - (time.monotonic() - self.started_at)))
        if left >= 120:
            return f"about {left // 60} minutes"
        if left >= 60:
            return "about a minute"
        return f"about {max(10, left // 10 * 10)} seconds"

    # -- finishing ---------------------------------------------------------

    def _coverage(self) -> dict[str, str]:
        """How each stage stands: "" (not covered) or how it was established.

        Deliberately not a boolean. An agent running out of time will fill the
        gaps from what it can infer -- which is the right instinct, and it says
        so in ``confidence`` -- but a tick that treats a guess and an answer the
        same misleads the lead watching the checklist and the operator reading
        the interview afterwards.
        """
        return {stage: self._covered.get(stage, "") for stage in realtime.STAGE_IDS}

    def transcript_turns(self) -> list[dict[str, str]]:
        return [
            {"role": u.role, "content": u.text.strip()}
            for u in sorted(self._items.values(), key=lambda u: u.at)
            if u.text.strip()
        ]

    def _finalise(self) -> str:
        """Store the call and queue the pipeline. Runs off the event loop.

        Shares the video interview's storage path deliberately: the transcript
        the pipeline scopes should not depend on which way the lead talked to
        us.
        """
        turns = self.transcript_turns()
        payload = {
            "transcript": turns,
            "channel": "voice",
            "model": self.settings.openai_realtime_model,
            "ended": self.reason,
            "duration_seconds": int(time.monotonic() - self.started_at),
            "discovery": {
                "coverage": self._coverage(),
                "findings": [f.as_dict() for f in self._findings],
                "playback": self._playback,
            },
        }

        session = SessionLocal()
        try:
            interview = record_interview(
                session, conversation_id=self.conversation_id, payload=payload
            )
            status = interview.status
            interview_id = interview.id
            has_transcript = bool(interview.transcript)
        except DuplicateInterview as exc:
            logger.warning("voice %s: %s", self.interview_id, exc)
            return str(exc.status)
        except Exception:
            logger.exception("voice %s: could not store the transcript", self.interview_id)
            return "failed"
        finally:
            session.close()

        logger.info(
            "voice %s finished (%s, %d turns, %d/%d stages)",
            self.interview_id, self.reason, len(turns),
            sum(1 for how in self._covered.values() if how not in {"inferred", "unconfirmed"}),
            len(realtime.STAGE_IDS),
        )

        if has_transcript:
            # Off the socket's thread: the pipeline is minutes of model
            # calls and the lead is not waiting on it.
            threading.Thread(
                target=process_interview,
                args=(interview_id,),
                name=f"voice-pipeline-{interview_id}",
                daemon=True,
            ).start()

        return status

    # -- browser socket helpers -------------------------------------------

    async def _send(self, event: dict[str, Any]) -> None:
        if self.client.client_state is not WebSocketState.CONNECTED:
            return
        try:
            await self.client.send_text(json.dumps(event))
        except (WebSocketDisconnect, RuntimeError):
            pass

    async def _close_client(self) -> None:
        if self.client.client_state is WebSocketState.CONNECTED:
            try:
                await self.client.close()
            except RuntimeError:
                pass


def lead_context(name: str | None, company: str | None, email: str | None) -> str:
    """What is known about the lead before they say a word."""
    known = [
        f"Name: {name}" if name else None,
        f"Company: {company}" if company else None,
        f"Email: {email}" if email else None,
    ]
    known = [k for k in known if k]
    if not known:
        return (
            "You know nothing about them yet -- not even their name. Find out "
            "early, without making it feel like a form."
        )
    return (
        "What you already know about them (do not read it back as a list, just "
        "use it): " + "; ".join(known) + "."
    )


def _decode(raw: str | bytes) -> dict[str, Any]:
    try:
        event = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return event if isinstance(event, dict) else {}


def _b64d(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        return b""
    try:
        return base64.b64decode(value)
    except Exception:
        return b""


__all__ = ["VoiceInterview", "lead_context"]
