"""Voice channel: browser <-> backend WebSocket (SPEC sections 11-12).

    client -> server   binary PCM16 mono 16 kHz frames; {"type": "end"}
    server -> client   binary PCM16 mono 16 kHz TTS audio;
                       {"type": "transcript", "role", "text", "final"}; {"type": "interrupt"};
                       {"type": "ended"}; {"type": "error", "message"}

Each final STT utterance runs one agent turn. Reply sentences go to TTS as soon as they are
complete. Barge-in (visitor speaks while the assistant is audible) bumps `generation`: any
sentence or audio chunk from an older generation is dropped, the LLM stream stops, the client
is told to flush playback, and the stored reply is cut down to what was actually spoken.
"""

import asyncio
import contextlib
import json
import logging
import statistics
import time
import uuid
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.agent import prompts
from app.agent.service import (
    ConversationClosed,
    ConversationNotFound,
    end_conversation,
    get_status,
    handle_message,
    set_last_reply,
)
from app.config import get_settings
from app.db.models import ConversationStatus
from app.deps import get_llm, get_sender, get_sessions, get_stt, get_tts
from app.llm.client import LLMClient, LLMError
from app.logging_setup import conversation_context
from app.pipeline.notify import EmailSender
from app.pipeline.run import run_pipeline_if_ended
from app.voice.stt import STTError, STTEvent, STTProvider, STTStream
from app.voice.tts import BYTES_PER_SECOND, TTSError, TTSProvider
from app.voice.vad import EnergyVAD

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice"])

MAX_CALL_SECONDS = 600  # SPEC section 12: 10-minute hard limit

# Background pipeline runs started from voice calls; held so they aren't garbage-collected.
_background: set[asyncio.Task[None]] = set()


class Socket(Protocol):
    """The parts of a WebSocket the session uses (a fake one stands in for it in tests)."""

    async def receive(self) -> MutableMapping[str, Any]: ...

    async def send_text(self, data: str) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def close(self, code: int = 1000, reason: str | None = None) -> None: ...


@dataclass
class VoiceSession:
    ws: Socket
    conversation_id: uuid.UUID
    sessions: async_sessionmaker[AsyncSession]
    llm: LLMClient
    sender: EmailSender
    stt_provider: STTProvider
    tts: TTSProvider
    max_seconds: float = MAX_CALL_SECONDS
    clock: Callable[[], float] = time.monotonic
    vad: EnergyVAD = field(default_factory=EnergyVAD)

    generation: int = 0
    playback_until: float = 0.0  # estimated end of the client's audio queue (clock time)
    spoken: list[tuple[float, str]] = field(default_factory=list)  # (playback start, sentence)
    latencies_ms: list[float] = field(default_factory=list)
    ended: bool = False

    _stt: STTStream | None = None
    _turn: asyncio.Task[None] | None = None
    _speaker: asyncio.Task[None] | None = None
    _settle: asyncio.Task[None] | None = None
    _utterance_at: float = 0.0
    _first_audio_pending: bool = False
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    # --- sending ----------------------------------------------------------------------

    async def _send_json(self, payload: dict[str, Any]) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(payload))

    async def _send_audio(self, chunk: bytes) -> None:
        async with self._send_lock:
            await self.ws.send_bytes(chunk)
        start = max(self.clock(), self.playback_until)
        self.playback_until = start + len(chunk) / BYTES_PER_SECOND

    def assistant_audible(self) -> bool:
        speaking = self._speaker is not None and not self._speaker.done()
        return speaking or self.clock() < self.playback_until

    def busy(self) -> bool:
        return self.assistant_audible() or (self._turn is not None and not self._turn.done())

    # --- speaking ---------------------------------------------------------------------

    async def _speak(self, generation: int, sentences: asyncio.Queue[str | None]) -> None:
        while (sentence := await sentences.get()) is not None:
            if generation != self.generation:
                return
            self.spoken.append((max(self.clock(), self.playback_until), sentence))
            await self._send_json(
                {"type": "transcript", "role": "assistant", "text": sentence, "final": True}
            )
            try:
                async for chunk in self.tts.synthesize(sentence):
                    if generation != self.generation:
                        return
                    if self._first_audio_pending:
                        self._first_audio_pending = False
                        latency = (self.clock() - self._utterance_at) * 1000
                        self.latencies_ms.append(latency)
                        logger.info(
                            "voice latency conversation=%s ms=%.0f",
                            self.conversation_id,
                            latency,
                        )
                    await self._send_audio(chunk)
            except TTSError:
                # The transcript was already sent, so the visitor can still read it.
                logger.exception("TTS failed for a sentence in %s", self.conversation_id)

    async def say(self, text: str) -> None:
        """Speak a fixed line (greeting, time limit) outside any agent turn."""
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        await queue.put(text)
        await queue.put(None)
        self._speaker = asyncio.create_task(self._speak(self.generation, queue))
        # asyncio.wait doesn't raise if a barge-in cancels the speaker.
        await asyncio.wait({self._speaker})

    async def _wait_for_playback(self) -> None:
        if self._speaker is not None:
            await asyncio.wait({self._speaker})
        remaining = self.playback_until - self.clock()
        if remaining > 0:
            await asyncio.sleep(remaining)

    # --- turns ------------------------------------------------------------------------

    async def interrupt(self, reason: str) -> None:
        """Barge-in: drop everything from the current generation and keep only spoken text."""
        if not self.busy():
            return
        self.generation += 1
        now = self.clock()
        audible = self.assistant_audible()
        if self._speaker is not None and not self._speaker.done():
            self._speaker.cancel()
        self.playback_until = now
        if audible:
            await self._send_json({"type": "interrupt"})
        spoken = " ".join(text for start, text in self.spoken if start < now)
        logger.info(
            "barge-in (%s) in %s; kept %d chars of the reply",
            reason,
            self.conversation_id,
            len(spoken),
        )
        turn = self._turn
        if turn is not None:
            # Fix up the stored reply once that turn has committed, without blocking audio.
            previous = self._settle
            self._settle = asyncio.create_task(self._settle_reply(turn, previous, spoken))

    async def _settle_reply(
        self,
        turn: asyncio.Task[None],
        previous: asyncio.Task[None] | None,
        spoken: str,
    ) -> None:
        if previous is not None:
            await previous
        with contextlib.suppress(asyncio.CancelledError):
            await turn
        await set_last_reply(self.sessions, self.conversation_id, spoken)

    async def _run_turn(
        self,
        generation: int,
        text: str,
        queue: asyncio.Queue[str | None],
        settle_first: asyncio.Task[None] | None,
    ) -> None:
        async def emit(sentence: str) -> None:
            if generation == self.generation:
                await queue.put(sentence)

        ended = False
        try:
            # Wait for the interrupted turn's reply to be cut down first. This is the settle
            # task as of when this turn was created: a later one waits on *this* turn.
            if settle_first is not None:
                await settle_first
            result = await handle_message(
                self.sessions,
                self.llm,
                self.conversation_id,
                text,
                emit,
                should_stop=lambda: generation != self.generation,
            )
            ended = result.ended
        except ConversationClosed:
            ended = True
        except LLMError:
            logger.exception("LLM failed during voice turn in %s", self.conversation_id)
            await emit(prompts.VOICE_TROUBLE)
        finally:
            await queue.put(None)
        if ended and generation == self.generation:
            await self._wait_for_playback()
            await self.finish(by_visitor=False)

    async def on_utterance(self, text: str) -> None:
        await self._send_json({"type": "transcript", "role": "user", "text": text, "final": True})
        if self.busy():
            await self.interrupt("new utterance")
        generation = self.generation
        self.spoken = []
        self._utterance_at = self.clock()
        self._first_audio_pending = True
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._speaker = asyncio.create_task(self._speak(generation, queue))
        self._turn = asyncio.create_task(self._run_turn(generation, text, queue, self._settle))

    async def on_stt_event(self, event: STTEvent) -> None:
        if event.kind == "final":
            await self.on_utterance(event.text)
            return
        if event.kind == "partial":
            await self._send_json(
                {"type": "transcript", "role": "user", "text": event.text, "final": False}
            )
        if self.assistant_audible() and (event.kind == "speech_started" or event.text.strip()):
            await self.interrupt(f"stt {event.kind}")

    async def on_audio(self, pcm: bytes) -> None:
        if self._stt is not None:
            await self._stt.send(pcm)
        if self.vad.feed(pcm) and self.assistant_audible():
            await self.interrupt("vad")

    # --- lifecycle --------------------------------------------------------------------

    async def finish(self, by_visitor: bool) -> None:
        if self.ended:
            return
        self.ended = True
        if by_visitor:
            await self.interrupt("call ended")
            if self._settle is not None:
                await self._settle
            with contextlib.suppress(ConversationNotFound):
                await end_conversation(self.sessions, self.conversation_id)
        if self.latencies_ms:
            ordered = sorted(self.latencies_ms)
            p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
            logger.info(
                "voice call %s latency p50=%.0fms p95=%.0fms turns=%d",
                self.conversation_id,
                statistics.median(ordered),
                p95,
                len(ordered),
            )
        task = asyncio.create_task(
            run_pipeline_if_ended(
                self.conversation_id, sessions=self.sessions, llm=self.llm, sender=self.sender
            )
        )
        _background.add(task)
        task.add_done_callback(_background.discard)
        with contextlib.suppress(Exception):
            await self._send_json({"type": "ended"})
            await self.ws.close()

    async def _receive_loop(self) -> None:
        while not self.ended:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes"):
                await self.on_audio(message["bytes"])
            elif message.get("text"):
                with contextlib.suppress(json.JSONDecodeError):
                    if json.loads(message["text"]).get("type") == "end":
                        await self.finish(by_visitor=True)
                        return

    async def _stt_loop(self) -> None:
        assert self._stt is not None
        async for event in self._stt.events():
            await self.on_stt_event(event)

    async def _time_limit(self) -> None:
        await asyncio.sleep(self.max_seconds)
        logger.info("voice call %s hit the time limit", self.conversation_id)
        await self.interrupt("time limit")
        await self.say(prompts.VOICE_TIME_LIMIT)
        await self._wait_for_playback()
        await self.finish(by_visitor=True)

    async def run(self) -> None:
        try:
            self._stt = await self.stt_provider.open()
        except STTError:
            logger.exception("could not open STT for %s", self.conversation_id)
            await self._send_json({"type": "error", "message": "Voice is unavailable."})
            await self.ws.close(code=1011)
            return
        loops = [
            asyncio.create_task(self._receive_loop()),
            asyncio.create_task(self._stt_loop()),
            asyncio.create_task(self._time_limit()),
        ]
        try:
            await self.say(prompts.GREETING)  # already stored as the first message
            done, _ = await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.cancelled() and (error := task.exception()) is not None:
                    if not isinstance(error, WebSocketDisconnect | STTError):
                        raise error
                    logger.warning("voice call %s stopped: %r", self.conversation_id, error)
        finally:
            for task in loops:
                task.cancel()
            for running in (self._turn, self._speaker):
                if running is not None and not running.done():
                    running.cancel()
            await self._stt.close()
        # An unexpected drop leaves the conversation active so the visitor can continue in
        # text; stale active conversations are swept up later (SPEC section 17).


@router.websocket("/ws/voice/{conversation_id}")
async def voice(
    websocket: WebSocket,
    conversation_id: uuid.UUID,
    sessions: Annotated[async_sessionmaker[AsyncSession], Depends(get_sessions)],
    llm: Annotated[LLMClient, Depends(get_llm)],
    sender: Annotated[EmailSender, Depends(get_sender)],
    stt: Annotated[STTProvider | None, Depends(get_stt)],
    tts: Annotated[TTSProvider | None, Depends(get_tts)],
) -> None:
    origin = websocket.headers.get("origin")
    if origin is not None and origin not in get_settings().allowed_origins:
        await websocket.close(code=4403)
        return
    try:
        status = await get_status(sessions, conversation_id)
    except ConversationNotFound:
        await websocket.close(code=4404)
        return
    if status is not ConversationStatus.ACTIVE:
        await websocket.close(code=4409)
        return
    await websocket.accept()
    if stt is None or tts is None:
        # Nothing was said yet, so this closes the conversation as done (no pipeline run).
        await end_conversation(sessions, conversation_id)
        await websocket.send_text(
            json.dumps({"type": "error", "message": "Voice is not available right now."})
        )
        await websocket.close(code=1011)
        return
    session = VoiceSession(websocket, conversation_id, sessions, llm, sender, stt, tts)
    try:
        with conversation_context(conversation_id):
            await session.run()
    finally:
        if websocket.client_state is WebSocketState.CONNECTED and not session.ended:
            with contextlib.suppress(Exception):
                await websocket.close()
