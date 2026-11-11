"""Streaming speech-to-text behind an interface, with a Deepgram implementation.

Audio in: PCM16 mono 16 kHz. Events out: partial transcripts while the visitor speaks, a final
transcript per utterance (sent to the agent), and speech-started signals (for barge-in).
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from app.config import Settings

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000


class STTError(Exception):
    pass


@dataclass(frozen=True)
class STTEvent:
    kind: Literal["partial", "final", "speech_started"]
    text: str = ""


class STTStream(Protocol):
    async def send(self, pcm: bytes) -> None: ...

    def events(self) -> AsyncIterator[STTEvent]: ...

    async def close(self) -> None: ...


class STTProvider(Protocol):
    async def open(self) -> STTStream: ...


# --- Deepgram -----------------------------------------------------------------------------


@dataclass
class DeepgramParser:
    """Turns Deepgram live messages into STTEvents. Pure, so it's unit-testable.

    Deepgram sends `is_final` segments within an utterance and marks its end with
    `speech_final` (endpointing) or a separate `UtteranceEnd` message.
    """

    segments: list[str] = field(default_factory=list)

    def _flush(self) -> list[STTEvent]:
        text = " ".join(self.segments).strip()
        self.segments = []
        return [STTEvent("final", text)] if text else []

    def feed(self, message: dict[str, Any]) -> list[STTEvent]:
        kind = message.get("type")
        if kind == "SpeechStarted":
            return [STTEvent("speech_started")]
        if kind == "UtteranceEnd":
            return self._flush()
        if kind != "Results":
            return []
        alternatives = message.get("channel", {}).get("alternatives") or [{}]
        text = str(alternatives[0].get("transcript", "")).strip()
        if not message.get("is_final"):
            so_far = " ".join([*self.segments, text]).strip()
            return [STTEvent("partial", so_far)] if text else []
        if text:
            self.segments.append(text)
        events = [STTEvent("partial", " ".join(self.segments))] if text else []
        if message.get("speech_final"):
            events += self._flush()
        return events


class DeepgramStream:
    KEEPALIVE_SECONDS = 5

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._parser = DeepgramParser()
        self._keepalive = asyncio.create_task(self._keep_alive())

    async def _keep_alive(self) -> None:
        # Deepgram closes idle streams; KeepAlive covers silences such as TTS playback.
        with contextlib.suppress(WebSocketException):
            while True:
                await asyncio.sleep(self.KEEPALIVE_SECONDS)
                await self._ws.send(json.dumps({"type": "KeepAlive"}))

    async def send(self, pcm: bytes) -> None:
        try:
            await self._ws.send(pcm)
        except WebSocketException as exc:
            raise STTError(f"Deepgram send failed: {exc}") from exc

    async def events(self) -> AsyncIterator[STTEvent]:
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    continue
                for event in self._parser.feed(json.loads(raw)):
                    yield event
        except WebSocketException as exc:
            raise STTError(f"Deepgram stream failed: {exc}") from exc

    async def close(self) -> None:
        self._keepalive.cancel()
        with contextlib.suppress(WebSocketException):
            await self._ws.send(json.dumps({"type": "CloseStream"}))
            await self._ws.close()


class DeepgramSTT:
    URL = "wss://api.deepgram.com/v1/listen"
    PARAMS = {
        "model": "nova-3",
        "encoding": "linear16",
        "sample_rate": str(SAMPLE_RATE),
        "channels": "1",
        "interim_results": "true",
        "smart_format": "true",
        "endpointing": "300",  # ms of silence that ends an utterance
        "utterance_end_ms": "1000",
        "vad_events": "true",
    }

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def open(self) -> DeepgramStream:
        try:
            ws = await connect(
                f"{self.URL}?{urlencode(self.PARAMS)}",
                additional_headers={"Authorization": f"Token {self._api_key}"},
                open_timeout=10,
            )
        except (OSError, WebSocketException) as exc:
            raise STTError(f"could not connect to Deepgram: {exc}") from exc
        return DeepgramStream(ws)


def build_stt(settings: Settings) -> STTProvider:
    if not settings.stt_api_key:
        raise STTError("STT_API_KEY is not set")
    if settings.stt_provider == "deepgram":
        return DeepgramSTT(settings.stt_api_key)
    raise STTError(f"unknown STT provider {settings.stt_provider!r}")
