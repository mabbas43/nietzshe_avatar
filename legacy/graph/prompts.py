"""Loads agent prompts from /prompts as plain editable files.

Prompts are read fresh unless cached explicitly, so editing a file and re-running
`python -m evals.run` picks up the change without touching any code.
"""

from __future__ import annotations

from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load(name: str) -> str:
    """Return the raw text of prompts/<name>.md."""
    path = PROMPT_DIR / f"{name}.md"
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in PROMPT_DIR.glob("*.md")))
        raise FileNotFoundError(f"No prompt {name!r} in {PROMPT_DIR} (have: {available})")
    return path.read_text(encoding="utf-8")


def render(name: str, **values: object) -> str:
    """Load a prompt and substitute $placeholders.

    Uses ``safe_substitute`` so unmatched ``$`` in prose is left alone rather
    than raising.
    """
    return Template(load(name)).safe_substitute(
        {k: _stringify(v) for k, v in values.items()}
    )


def _stringify(value: object) -> str:
    if isinstance(value, (list, tuple)):
        return "\n".join(f"- {item}" for item in value) or "- (none given)"
    return str(value)
