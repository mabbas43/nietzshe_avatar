"""Loads the fake transcripts in evals/transcripts/.

Each file is markdown with a small YAML-ish front matter block:

    ---
    name: good_fit
    label: Good fit
    expect_decision: proceed
    ---
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

TRANSCRIPT_DIR = Path(__file__).resolve().parent / "transcripts"

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)

# Fixed order so the report reads the same way every run.
ORDER = ["good_fit", "bad_fit", "vague", "over_budget", "enterprise"]


@dataclass(frozen=True)
class Scenario:
    name: str
    label: str
    expect_decision: str
    transcript: str


def _parse(path: Path) -> Scenario:
    raw = path.read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(raw)
    if not match:
        raise ValueError(f"{path} is missing its --- front matter --- block")

    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()

    return Scenario(
        name=meta.get("name", path.stem),
        label=meta.get("label", path.stem),
        expect_decision=meta.get("expect_decision", "proceed"),
        transcript=raw[match.end() :].strip(),
    )


def load_scenarios(only: list[str] | None = None) -> list[Scenario]:
    found = {p.stem: _parse(p) for p in TRANSCRIPT_DIR.glob("*.md")}
    ordered = [found[n] for n in ORDER if n in found]
    ordered += [s for n, s in sorted(found.items()) if n not in ORDER]

    if only:
        wanted = set(only)
        missing = wanted - {s.name for s in ordered}
        if missing:
            raise SystemExit(
                f"Unknown scenario(s): {', '.join(sorted(missing))}. "
                f"Available: {', '.join(s.name for s in ordered)}"
            )
        ordered = [s for s in ordered if s.name in wanted]

    return ordered
