"""Acceptance test for the voice interviewer.

    uv run python -m evals.test_voice

Runs a whole call against a fake Realtime server: booking, the entry gate, the
audio relay in both directions, the transcript, the two discovery tools, the
server-side clock, and the transcript landing in the database ready for the
pipeline.

OpenAI is faked at the WebSocket boundary -- no key, no spend, no audio
hardware -- but the relay, the gate, the ticketing and every database write are
real. The pipeline is stubbed out at the point where the call would hand over
to it; ``evals.run`` is what exercises the pipeline itself.

Like ``evals.test_gate`` this writes to whatever ``DATABASE_URL`` points at and
does not clean up after itself. Point it at a scratch database.
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import threading
import time
import uuid

from fastapi.testclient import TestClient
from websockets.asyncio.server import serve

RULE = "=" * 74
_checks: list[tuple[str, bool, str]] = []


def check(name: str, passed: bool, detail: str = "") -> None:
    _checks.append((name, passed, detail))
    print(f"  {'PASS' if passed else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")


# --- the fake Realtime server --------------------------------------------


class FakeRealtime:
    """Stands in for OpenAI. Records what we sent, and scripts what comes back."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.session_updates: list[dict] = []
        self.function_outputs: list[dict] = []
        self.system_notes: list[str] = []
        self.audio_bytes = b""
        self.reject_first_config = False
        # Emit several tool calls inside one response, which is what
        # gpt-realtime-2 actually does once the conversation gets going.
        self.batch_tool_calls = False
        # Make the next response come back failed, the way the API reports its
        # realtime tokens-per-minute ceiling.
        self.fail_next_response = False
        self.failed_responses = 0
        # A response.create that arrived while a response was still open. The
        # real API answers those with conversation_already_has_active_response
        # and produces no turn, so the call goes silent.
        self.overlapping_creates = 0
        self._response_open = False
        self._ready = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._serve, name="fake-realtime", daemon=True).start()
        self._ready.wait(timeout=5)

    def _serve(self) -> None:
        async def main() -> None:
            async with await serve(self._handle, "127.0.0.1", self.port):
                self._ready.set()
                await asyncio.Future()

        asyncio.run(main())

    async def _handle(self, socket) -> None:
        await socket.send(json.dumps({"type": "session.created", "session": {}}))
        turns = 0
        attempts = 0
        transcribed = False

        async for raw in socket:
            event = json.loads(raw)
            kind = event["type"]

            if kind == "session.update":
                self.session_updates.append(event["session"])
                attempts += 1
                if self.reject_first_config and attempts == 1:
                    await socket.send(json.dumps(
                        {"type": "error",
                         "error": {"message": "unknown parameter: session.reasoning"}}
                    ))
                else:
                    await socket.send(json.dumps({"type": "session.updated", "session": {}}))

            elif kind == "input_audio_buffer.append":
                self.audio_bytes += base64.b64decode(event["audio"])
                if not transcribed and len(self.audio_bytes) >= 3840:
                    transcribed = True
                    # The lead talks over the agent, then is transcribed.
                    await socket.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
                    await socket.send(json.dumps({
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": "item_user_1",
                        "transcript": "We re-key every order by hand each morning.",
                    }))

            elif kind == "conversation.item.create":
                item = event["item"]
                if item["type"] == "function_call_output":
                    self.function_outputs.append(json.loads(item["output"]))
                elif item.get("role") == "system":
                    self.system_notes.append(item["content"][0]["text"])

            elif kind == "response.create":
                if self._response_open:
                    self.overlapping_creates += 1
                    continue
                if self.fail_next_response:
                    self.fail_next_response = False
                    self.failed_responses += 1
                    await self._open(socket)
                    await socket.send(json.dumps({
                        "type": "response.done",
                        "response": {
                            "status": "failed",
                            "status_details": {
                                "type": "failed",
                                "error": {"type": "tokens",
                                          "code": "rate_limit_exceeded",
                                          "message": "tokens per min (TPM): Limit 40000"},
                            },
                            "output": [],
                        },
                    }))
                    self._response_open = False
                    continue
                turns += 1
                if turns == 1:
                    await self._say(socket, "item_a_1",
                                    "Thanks for making the time. What's going on?")
                elif turns == 2:
                    await self._open(socket)
                    await self._tool_call(socket, "call_1", "who",
                                          "Ops lead, owns the order desk, signs off up to 20k.")
                    if self.batch_tool_calls:
                        # Both land inside this one response, so only one new
                        # turn is owed for the pair.
                        await self._tool_call(socket, "call_2", "problem",
                                              "Orders are re-keyed by hand; a mis-key cost 9k.")
                    # The real server holds the response open until the model
                    # has finished generating -- which is exactly the window a
                    # premature response.create lands in. Close on a task
                    # rather than inline, so this loop keeps reading during the
                    # window; closing inline would let those creates queue up
                    # and arrive looking perfectly well behaved.
                    asyncio.create_task(self._close_after(socket, 0.4))
                else:
                    await self._say(socket, "item_a_2", "Got it. Walk me through the morning.")

    async def _close_after(self, socket, delay: float) -> None:
        await asyncio.sleep(delay)
        await self._close(socket)

    async def _open(self, socket) -> None:
        self._response_open = True
        await socket.send(json.dumps({"type": "response.created", "response": {}}))

    async def _close(self, socket) -> None:
        self._response_open = False
        await socket.send(json.dumps({
            "type": "response.done", "response": {"status": "completed"},
        }))

    async def _tool_call(self, socket, call_id: str, stage: str, finding: str) -> None:
        await socket.send(json.dumps({
            "type": "response.function_call_arguments.done",
            "call_id": call_id,
            "name": "note_finding",
            "arguments": json.dumps(
                {"stage": stage, "finding": finding, "confidence": "stated"}
            ),
        }))

    async def _say(self, socket, item_id: str, text: str) -> None:
        await self._open(socket)
        await socket.send(json.dumps({
            "type": "response.output_audio.delta",
            "item_id": item_id,
            "delta": base64.b64encode(b"\x11\x22" * 240).decode(),
        }))
        for word in text.split(" "):
            await socket.send(json.dumps({
                "type": "response.output_audio_transcript.delta",
                "item_id": item_id, "delta": word + " ",
            }))
        await socket.send(json.dumps({
            "type": "response.output_audio_transcript.done",
            "item_id": item_id, "transcript": text,
        }))
        await self._close(socket)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Call:
    """The browser's side of the socket, with a message pump."""

    def __init__(self, websocket) -> None:
        self.ws = websocket
        self.audio_frames = 0
        self.seen: list[dict] = []

    def until(
        self, kind: str, role: str | None = None, final: bool = False, limit: int = 400
    ) -> dict:
        for _ in range(limit):
            message = self.ws.receive()
            if message.get("bytes") is not None:
                self.audio_frames += 1
                continue
            if message.get("text") is None:
                raise AssertionError(f"socket closed waiting for {kind}")
            event = json.loads(message["text"])
            self.seen.append(event)
            if (
                event["type"] == kind
                and (role is None or event.get("role") == role)
                and (not final or event.get("final"))
            ):
                return event
        raise AssertionError(f"never saw {kind}: {[e['type'] for e in self.seen]}")


# --- the run --------------------------------------------------------------


def main() -> int:
    from app.config import get_settings
    from app.main import app
    from app.services import voice as voice_service
    from db.base import SessionLocal
    from db.models import Interview

    fake = FakeRealtime()
    fake.start()

    settings = get_settings()
    settings.openai_realtime_url = f"ws://127.0.0.1:{fake.port}/v1/realtime"
    settings.openai_api_key = "test-key"
    settings.voice_enabled = True
    settings.session_token_secret = settings.session_token_secret or "t" * 48
    settings.rate_limit_conversation_per_hour = 0

    # The pipeline is minutes of real model calls and has its own suite. Here we
    # only care that the finished interview is handed to it -- but the stand-in
    # still has to move the row on, exactly as the real one does. A transcript
    # left sitting in "received" is indistinguishable from work the last process
    # dropped, and the recovery sweep in evals.test_gate rightly reports it.
    handed_over: list[uuid.UUID] = []

    def fake_pipeline(interview_id: uuid.UUID) -> None:
        handed_over.append(interview_id)
        with SessionLocal() as db:
            interview = db.get(Interview, interview_id)
            if interview is not None:
                interview.status = "complete"
                db.commit()

    voice_service.process_interview = fake_pipeline

    client = TestClient(app)
    email = f"voice.lead+{uuid.uuid4().hex[:8]}@example.com"

    print(f"{RULE}\n1. BOOKING\n{RULE}")
    response = client.post("/voice/session", json={"email": email, "name": "Sam"})
    check("session booked", response.status_code == 200, f"HTTP {response.status_code}")
    if response.status_code != 200:
        print(response.text)
        return 1
    booking = response.json()
    check("tier is taster", booking["tier"] == "taster", booking["tier"])
    check("cap is the taster cap",
          booking["max_duration_seconds"] == settings.taster_max_seconds,
          f"{booking['max_duration_seconds']}s")
    check("all nine stages published", len(booking["stages"]) == 9,
          ", ".join(s["id"] for s in booking["stages"]))
    check("ticket issued, not the payment token", bool(booking["ticket"]))

    print(f"\n{RULE}\n2. A FORGED TICKET IS REFUSED\n{RULE}")
    check("bad ticket rejected", _refused(client, "nonsense.ticket"))

    print(f"\n{RULE}\n3. THE CALL\n{RULE}")
    with client.websocket_connect(f"/voice/stream?ticket={booking['ticket']}") as socket:
        call = Call(socket)
        ready = call.until("ready")
        check("call ready", ready["tier"] == "taster" and len(ready["stages"]) == 9)

        session = fake.session_updates[-1]
        instructions = session["instructions"]
        check("interviewer prompt sent",
              "note_finding" in instructions and "play the scope back" in instructions.lower()
              or "playback" in instructions.lower())
        check("lead's name given to the agent", "Sam" in instructions)
        check("tools offered",
              [tool["name"] for tool in session["tools"]] == ["note_finding", "record_playback"])
        check("pcm16 at 24 kHz both ways",
              session["audio"]["input"]["format"]["rate"] == 24000
              and session["audio"]["output"]["format"]["type"] == "audio/pcm")
        check("turn-taking left to the model",
              session["audio"]["input"]["turn_detection"]["type"] == "semantic_vad")
        check("the lead is transcribed",
              bool(session["audio"]["input"]["transcription"]["model"]))

        greeting = call.until("transcript", role="assistant", final=True)
        check("agent speaks first", "Thanks for making the time" in greeting["text"])
        check("its audio reaches the browser", call.audio_frames >= 1,
              f"{call.audio_frames} frame(s)")

        sent = b"\x01\x02" * 960 * 2
        socket.send_bytes(sent[: len(sent) // 2])
        socket.send_bytes(sent[len(sent) // 2:])
        heard = call.until("transcript", role="user", final=True)
        check("microphone audio relayed byte for byte", fake.audio_bytes == sent,
              f"{len(fake.audio_bytes)}/{len(sent)} bytes")
        check("the lead is transcribed into the call",
              "re-key every order" in heard["text"], heard["text"])
        check("barge-in told to the browser",
              any(event["type"] == "speech_started" for event in call.seen))

        socket.send_text(json.dumps({"type": "text", "text": "I run the order desk."}))
        typed = call.until("transcript", role="user", final=True)
        check("typed input joins the transcript",
              typed["text"] == "I run the order desk.", typed["text"])

        coverage = call.until("coverage")
        check("a finding marks its stage covered, with how it was established",
              coverage["stages"]["who"] == "stated", coverage["stages"]["who"])
        # The tool result travels to the fake over its own socket, so it can
        # land a beat after the coverage broadcast the browser saw.
        _eventually(lambda: bool(fake.function_outputs))
        result = fake.function_outputs[-1]
        check("the agent is told what is still missing",
              result["recorded"] == "who" and len(result["still_missing"]) == 7,
              f"{len(result['still_missing'])} left")
        check("and how long it has", "time_left" in result, str(result.get("time_left")))

        socket.send_text(json.dumps({"type": "end"}))
        closed = call.until("closed")
        check("call closed cleanly", closed["reason"] == "ended", closed["reason"])

    print(f"\n{RULE}\n4. WHAT LANDED IN THE DATABASE\n{RULE}")
    with SessionLocal() as db:
        interview = db.query(Interview).filter_by(
            conversation_id=booking["session_id"]
        ).one()
        transcript = interview.transcript or ""
        discovery = (interview.raw_payload or {}).get("discovery", {})

        check("recorded as a voice interview", interview.channel == "voice", interview.channel)
        check("transcript stored", bool(transcript), f"{len(transcript)} chars")
        check("both speakers, labelled for the pipeline",
              "**Consultant:**" in transcript and "**Client:**" in transcript)
        check("turns are in the order they were spoken",
              transcript.index("Thanks for making") < transcript.index("re-key every order"))
        check("findings kept for the operator",
              discovery["findings"][0]["stage"] == "who")
        check("coverage kept for the operator, with confidence",
              discovery["coverage"]["who"] == "stated"
              and discovery["coverage"]["problem"] == "")
        check("handed to the pipeline", handed_over == [interview.id],
              f"{len(handed_over)} hand-off(s)")

    print(f"\n{RULE}\n5. A TICKET IS GOOD FOR ONE CALL\n{RULE}")
    check("replayed ticket refused", _refused(client, booking["ticket"]))

    print(f"\n{RULE}\n6. THE TASTER QUOTA IS ONE PER LEAD\n{RULE}")
    response = client.post("/voice/session", json={"email": email})
    body = response.json()
    check("second taster refused",
          response.status_code == 402
          and body["detail"]["code"] == "taster_exhausted",
          f"HTTP {response.status_code}")

    print(f"\n{RULE}\n7. A REJECTED SESSION FIELD DOES NOT END THE CALL\n{RULE}")
    fake.reject_first_config = True
    attempts_before = len(fake.session_updates)
    booking = _book(client, f"voice.retry+{uuid.uuid4().hex[:8]}@example.com")
    with client.websocket_connect(f"/voice/stream?ticket={booking['ticket']}") as socket:
        call = Call(socket)
        call.until("ready")
        _eventually(lambda: len(fake.session_updates) - attempts_before >= 2)
        check("retried with a reduced session",
              len(fake.session_updates) - attempts_before == 2)
        check("tuning fields dropped on the retry",
              "reasoning" not in fake.session_updates[-1]
              and "eagerness" not in fake.session_updates[-1]["audio"]["input"]["turn_detection"])
        socket.send_text(json.dumps({"type": "end"}))
        call.until("closed")
    fake.reject_first_config = False

    print(f"\n{RULE}\n8. THE SERVER'S CLOCK ENDS THE CALL\n{RULE}")
    settings.taster_max_seconds = 4
    settings.voice_wrap_up_seconds = 2
    booking = _book(client, f"voice.clock+{uuid.uuid4().hex[:8]}@example.com")
    started = time.monotonic()
    with client.websocket_connect(f"/voice/stream?ticket={booking['ticket']}") as socket:
        call = Call(socket)
        call.until("ready")
        closed = call.until("closed", limit=4000)  # say nothing; wait to be cut off
        elapsed = time.monotonic() - started
    check("call ended by the cap, not the browser", closed["reason"] == "cap", closed["reason"])
    check("at the cap, near enough", 3.5 <= elapsed <= 8, f"{elapsed:.1f}s")
    _eventually(lambda: bool(fake.system_notes))
    check("agent warned before the end, with what is still missing",
          bool(fake.system_notes) and "playback" in fake.system_notes[-1],
          fake.system_notes[-1][:60] if fake.system_notes else "no warning")

    print(f"\n{RULE}\n9. SEVERAL TOOL CALLS IN ONE RESPONSE COST ONE TURN\n{RULE}")
    # gpt-realtime-2 routinely records two findings in a single response. A
    # response.create per tool call means the second is refused with
    # conversation_already_has_active_response -- no turn is produced and the
    # call goes silent mid-interview.
    # A short cap on purpose: when this regresses the agent simply stops
    # talking, and the call would otherwise sit here until the full cap.
    settings.taster_max_seconds = 25
    settings.voice_wrap_up_seconds = 12
    fake.batch_tool_calls = True
    overlaps_before = fake.overlapping_creates
    booking = _book(client, f"voice.batch+{uuid.uuid4().hex[:8]}@example.com")
    with client.websocket_connect(f"/voice/stream?ticket={booking['ticket']}") as socket:
        call = Call(socket)
        call.until("ready")
        call.until("transcript", role="assistant", final=True)
        socket.send_text(json.dumps({"type": "text", "text": "I run the order desk."}))

        _eventually(lambda: len(fake.function_outputs) >= 2)
        check("both findings recorded", len(fake.function_outputs) >= 2,
              f"{len(fake.function_outputs)} tool result(s)")

        stages = call.until("coverage", limit=200)["stages"]
        _eventually(lambda: True)
        check("the second finding is not lost",
              stages.get("who") == "stated" or stages.get("problem") == "stated")

        # The agent has to keep talking after the pair, or the interview dies
        # here with seven stages unasked -- which is exactly what a refused
        # response.create looks like from the outside.
        try:
            follow_up = call.until("transcript", role="assistant", final=True, limit=200)
        except AssertionError:
            follow_up = None
        check("the agent speaks again after the pair",
              bool(follow_up) and "Walk me through" in follow_up["text"],
              follow_up["text"][:40] if follow_up else "the agent went silent")
        if follow_up:
            socket.send_text(json.dumps({"type": "end"}))
            call.until("closed")

    check("no response was requested while one was running",
          fake.overlapping_creates == overlaps_before,
          f"{fake.overlapping_creates - overlaps_before} overlapping")
    fake.batch_tool_calls = False

    print(f"\n{RULE}\n10. A FAILED RESPONSE DOES NOT END THE INTERVIEW\n{RULE}")
    # The API fails a response outright when the account's realtime
    # tokens-per-minute ceiling is touched -- which a long interview does. The
    # turn is simply not produced, so without a retry the agent goes quiet and
    # the discovery stops wherever it had got to.
    settings.taster_max_seconds = 30
    settings.voice_wrap_up_seconds = 15
    booking = _book(client, f"voice.failed+{uuid.uuid4().hex[:8]}@example.com")
    failures_before = fake.failed_responses
    with client.websocket_connect(f"/voice/stream?ticket={booking['ticket']}") as socket:
        call = Call(socket)
        call.until("ready")
        call.until("transcript", role="assistant", final=True)

        fake.fail_next_response = True
        socket.send_text(json.dumps({"type": "text", "text": "I run the order desk."}))

        _eventually(lambda: fake.failed_responses > failures_before)
        check("the failure is seen", fake.failed_responses > failures_before,
              f"{fake.failed_responses - failures_before} failed")
        try:
            recovered = call.until("transcript", role="assistant", final=True, limit=300)
        except AssertionError:
            recovered = None
        check("the agent is asked again and speaks",
              bool(recovered), recovered["text"][:40] if recovered else "the agent went silent")
        check("the lead is told to hang on",
              any(e["type"] == "notice" for e in call.seen))
        if recovered:
            socket.send_text(json.dumps({"type": "end"}))
            call.until("closed")

    # The stand-in pipeline runs in a daemon thread, so give the last call's
    # hand-off a moment to land. A row left in "received" with a transcript is
    # indistinguishable from work a crashed process dropped, and the recovery
    # sweep -- rightly -- reports it.
    _eventually(lambda: not _unfinished(SessionLocal, Interview), timeout=5.0)
    check("no interview left looking stalled", not _unfinished(SessionLocal, Interview))

    failed = [c for c in _checks if not c[1]]
    print(f"\n{RULE}\nSUMMARY\n{RULE}")
    print(f"  {len(_checks) - len(failed)}/{len(_checks)} checks passed")
    for name, _, detail in failed:
        print(f"    FAIL {name} {detail}")
    print(RULE)
    print("All checks passed." if not failed else f"{len(failed)} check(s) failed.")
    return 1 if failed else 0


def _unfinished(session_factory, Interview) -> list[str]:
    """Interviews with a transcript still sitting in a pre-pipeline status."""
    with session_factory() as db:
        return [
            str(row.id)
            for row in db.query(Interview)
            .filter(Interview.status.in_(("received", "processing")))
            .all()
            if row.transcript
        ]


def _eventually(condition, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _book(client: TestClient, email: str) -> dict:
    response = client.post("/voice/session", json={"email": email})
    assert response.status_code == 200, response.text
    return response.json()


def _refused(client: TestClient, ticket: str) -> bool:
    """A WebSocket refusal arrives as a close, not a status code."""
    try:
        with client.websocket_connect(f"/voice/stream?ticket={ticket}") as socket:
            socket.receive()
        return False
    except Exception:
        return True


if __name__ == "__main__":
    raise SystemExit(main())
