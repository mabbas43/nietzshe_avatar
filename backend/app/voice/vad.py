"""Barge-in detection: a small energy VAD on the visitor's incoming audio.

The STT provider also reports speech, but its events lag by a few hundred milliseconds. This
runs on every incoming frame, so an interruption can stop playback quickly. The browser's
echo cancellation keeps the assistant's own voice out of the mic signal.
"""

import array
import math
from dataclasses import dataclass, field

SAMPLE_RATE = 16_000
WINDOW_MS = 20
WINDOW_BYTES = SAMPLE_RATE * WINDOW_MS // 1000 * 2


def rms(pcm: bytes) -> float:
    samples = array.array("h", pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


@dataclass
class EnergyVAD:
    """Reports the start of speech once enough loud windows arrive close together.

    `threshold` is RMS on the int16 scale (about -30 dBFS by default). Short gaps between
    loud windows (up to `hangover_ms`) don't reset the count, since speech isn't continuous.
    """

    threshold: float = 1000.0
    min_speech_ms: int = 200
    hangover_ms: int = 160
    _buffer: bytes = b""
    _speech_ms: int = 0
    _silence_ms: int = 0
    _in_speech: bool = field(default=False)

    def reset(self) -> None:
        self._buffer, self._speech_ms, self._silence_ms, self._in_speech = b"", 0, 0, False

    def feed(self, pcm: bytes) -> bool:
        """Feed audio; True exactly once when a new stretch of speech is detected."""
        self._buffer += pcm
        started = False
        while len(self._buffer) >= WINDOW_BYTES:
            window, self._buffer = self._buffer[:WINDOW_BYTES], self._buffer[WINDOW_BYTES:]
            if rms(window) >= self.threshold:
                self._speech_ms += WINDOW_MS
                self._silence_ms = 0
                if not self._in_speech and self._speech_ms >= self.min_speech_ms:
                    self._in_speech = True
                    started = True
            else:
                self._silence_ms += WINDOW_MS
                if self._silence_ms > self.hangover_ms:
                    self._speech_ms = 0
                    self._in_speech = False
        return started
