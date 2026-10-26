"""Turning a finished call into the text the pipeline reads.

The voice interview captures its own transcript as it is spoken, so this is
deliberately small: pull the turns out of the stored payload, and render them
as the speaker-labelled markdown ``graph/nodes.py`` attributes lines with.

It is a separate module from :mod:`app.services.voice` because the replay path
(``evals/replay.py``, ``scripts/replay.sh``) builds the same payload shape from
a fixture without holding a call.
"""

from __future__ import annotations

from typing import Any

ASSISTANT_ROLES = {"assistant", "agent", "consultant"}
USER_ROLES = {"user", "participant", "human", "client", "lead"}


def extract_transcript(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Pull the turns out of a stored call payload.

    A bare top-level ``transcript`` is the shape the voice call writes. The
    nested ``properties.transcript`` form is still read so an older row -- or a
    hand-rolled replay payload -- keeps working.
    """
    properties = payload.get("properties")
    if isinstance(properties, dict):
        transcript = properties.get("transcript")
        if isinstance(transcript, list):
            return [turn for turn in transcript if isinstance(turn, dict)]

    transcript = payload.get("transcript")
    if isinstance(transcript, list):
        return [turn for turn in transcript if isinstance(turn, dict)]
    return []


def format_transcript(
    turns: list[dict[str, Any]],
    *,
    assistant_label: str = "Consultant",
    user_label: str = "Client",
) -> str:
    """Render turns into the speaker-labelled markdown the graph expects.

    The pipeline's requirement extraction attributes lines by speaker, so the
    labels here have to match the shape the eval transcripts use.
    """
    lines: list[str] = []
    for turn in turns:
        content = str(turn.get("content") or "").strip()
        if not content:
            continue
        role = str(turn.get("role") or "").lower()
        if role in ASSISTANT_ROLES:
            speaker = assistant_label
        elif role in USER_ROLES:
            speaker = user_label
        elif role == "system":
            continue  # system priming is not part of the interview
        else:
            speaker = role.title() or "Speaker"
        lines.append(f"**{speaker}:** {content}")

    return "\n\n".join(lines)


__all__ = ["extract_transcript", "format_transcript"]
