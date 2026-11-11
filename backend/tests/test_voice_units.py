import json
import math
import struct
from collections.abc import AsyncIterator

import httpx
import pytest

from app.config import Settings
from app.voice.stt import DeepgramParser, STTError, STTEvent, build_stt
from app.voice.tts import CartesiaTTS, TTSError, build_tts, whole_samples
from app.voice.vad import EnergyVAD


def _tone(ms: int, amplitude: int) -> bytes:
    n = 16 * ms
    return struct.pack(f"<{n}h", *(int(amplitude * math.sin(i / 5)) for i in range(n)))


# --- VAD ----------------------------------------------------------------------------------


def test_vad_ignores_silence_and_short_blips() -> None:
    vad = EnergyVAD()
    assert not vad.feed(_tone(500, 50))
    assert not vad.feed(_tone(100, 8000))  # 100ms is below min_speech_ms
    assert not vad.feed(_tone(400, 0))


def test_vad_fires_once_per_stretch_of_speech() -> None:
    vad = EnergyVAD()
    fired = [vad.feed(_tone(20, 8000)) for _ in range(30)]
    assert fired.count(True) == 1
    assert fired.index(True) == 9  # 200ms of speech
    vad.feed(_tone(400, 0))  # long pause resets
    assert any(vad.feed(_tone(20, 8000)) for _ in range(15))


def test_vad_tolerates_short_gaps_inside_speech() -> None:
    vad = EnergyVAD()
    audio = (_tone(100, 8000) + _tone(60, 0)) * 2
    assert vad.feed(audio)


# --- Deepgram parser -----------------------------------------------------------------------


def _result(text: str, is_final: bool, speech_final: bool = False) -> dict[str, object]:
    return {
        "type": "Results",
        "is_final": is_final,
        "speech_final": speech_final,
        "channel": {"alternatives": [{"transcript": text}]},
    }


def test_deepgram_parser_builds_utterances_from_segments() -> None:
    parser = DeepgramParser()
    assert parser.feed({"type": "SpeechStarted"}) == [STTEvent("speech_started")]
    assert parser.feed(_result("I want", False)) == [STTEvent("partial", "I want")]
    assert parser.feed(_result("I want a bot", True)) == [STTEvent("partial", "I want a bot")]
    assert parser.feed(_result("for invoices", False)) == [
        STTEvent("partial", "I want a bot for invoices")
    ]
    events = parser.feed(_result("for invoices", True, speech_final=True))
    assert events[-1] == STTEvent("final", "I want a bot for invoices")
    assert parser.segments == []


def test_deepgram_parser_flushes_on_utterance_end_and_skips_empty() -> None:
    parser = DeepgramParser()
    assert parser.feed(_result("", False)) == []
    parser.feed(_result("hello there", True))
    assert parser.feed({"type": "UtteranceEnd"}) == [STTEvent("final", "hello there")]
    assert parser.feed({"type": "UtteranceEnd"}) == []
    assert parser.feed({"type": "Metadata"}) == []


def test_build_providers_need_keys() -> None:
    with pytest.raises(STTError):
        build_stt(Settings(stt_api_key=""))
    with pytest.raises(TTSError):
        build_tts(Settings(tts_api_key="k", tts_voice_id=""))
    assert build_stt(Settings(stt_api_key="k")) is not None
    assert build_tts(Settings(tts_api_key="k", tts_voice_id="v")) is not None


# --- TTS ------------------------------------------------------------------------------------


async def test_whole_samples_never_splits_a_sample() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for chunk in (b"\x01", b"\x02\x03", b"\x04\x05\x06", b""):
            yield chunk

    out = [c async for c in whole_samples(chunks())]
    assert all(len(c) % 2 == 0 for c in out)
    assert b"".join(out) == b"\x01\x02\x03\x04\x05\x06"


async def test_cartesia_streams_pcm_and_sends_expected_request() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["X-API-Key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"\x00\x01" * 100)

    tts = CartesiaTTS(
        "key", "voice", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    audio = b"".join([c async for c in tts.synthesize("Hello.")])
    assert len(audio) == 200
    body = seen["body"]
    assert isinstance(body, dict)
    assert seen["key"] == "key"
    assert body["transcript"] == "Hello."
    assert body["voice"] == {"mode": "id", "id": "voice"}
    assert body["output_format"]["sample_rate"] == 16000


async def test_cartesia_error_raises() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key"))
    )
    with pytest.raises(TTSError, match="401"):
        async for _ in CartesiaTTS("key", "voice", client=client).synthesize("Hi."):
            pass
