"""Streaming text-to-speech behind an interface, with a Cartesia implementation.

Output: raw PCM16 mono at 16 kHz, the same format the browser sends, so `audio.ts` plays it
without resampling. One `synthesize` call per sentence; audio streams as it's generated.
"""

import logging
from collections.abc import AsyncIterator
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # PCM16 mono


class TTSError(Exception):
    pass


class TTSProvider(Protocol):
    def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """Yield PCM16 chunks, each a whole number of samples."""
        ...


def whole_samples(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Re-chunk a byte stream so no chunk splits a 2-byte sample."""

    async def gen() -> AsyncIterator[bytes]:
        carry = b""
        async for chunk in chunks:
            data = carry + chunk
            cut = len(data) - len(data) % 2
            carry = data[cut:]
            if cut:
                yield data[:cut]

    return gen()


class CartesiaTTS:
    URL = "https://api.cartesia.ai/tts/bytes"
    VERSION = "2025-04-16"
    MODEL = "sonic-2"

    def __init__(self, api_key: str, voice_id: str, client: httpx.AsyncClient | None = None):
        self._api_key = api_key
        self._voice_id = voice_id
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5))

    async def _raw(self, text: str) -> AsyncIterator[bytes]:
        payload = {
            "model_id": self.MODEL,
            "transcript": text,
            "voice": {"mode": "id", "id": self._voice_id},
            "output_format": {
                "container": "raw",
                "encoding": "pcm_s16le",
                "sample_rate": SAMPLE_RATE,
            },
            "language": "en",
        }
        headers = {"X-API-Key": self._api_key, "Cartesia-Version": self.VERSION}
        try:
            async with self._client.stream(
                "POST", self.URL, json=payload, headers=headers
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")[:300]
                    raise TTSError(f"Cartesia returned {response.status_code}: {body}")
                async for chunk in response.aiter_bytes():
                    yield chunk
        except httpx.HTTPError as exc:
            raise TTSError(f"Cartesia request failed: {exc}") from exc

    def synthesize(self, text: str) -> AsyncIterator[bytes]:
        return whole_samples(self._raw(text))


def build_tts(settings: Settings) -> TTSProvider:
    if not (settings.tts_api_key and settings.tts_voice_id):
        raise TTSError("TTS_API_KEY and TTS_VOICE_ID must be set")
    if settings.tts_provider == "cartesia":
        return CartesiaTTS(settings.tts_api_key, settings.tts_voice_id)
    raise TTSError(f"unknown TTS provider {settings.tts_provider!r}")
