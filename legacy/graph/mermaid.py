"""Mermaid diagrams, kept honest.

The model draws the diagram; this module decides whether what came back is a
diagram at all.

A broken fence is worse than no diagram. Mermaid fails loudly and ugly -- GitHub
renders a red parse error where the architecture should be, and every other
reader gets a wall of syntax. Meanwhile the prose around it still says "the
diagram below", so the document is now wrong as well as broken. A document with
no picture and an honest sentence is strictly better, which is why
:func:`clean` returns ``None`` rather than trying to repair what it was given.

The checks here are deliberately shallow: first line names a real diagram type,
the body has at least one relationship in it, brackets balance. That is enough
to catch a model that returned prose, a truncated generation, or a fence inside
a fence -- which is every failure actually seen. Parsing mermaid properly would
mean shipping mermaid, and the cost of a false reject is one missing picture.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# The diagram types worth allowing. Anything else is likelier to be the model
# free-styling than a deliberate choice, and an unknown first token is the
# single clearest signal that what came back is not a diagram.
DIAGRAM_TYPES = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "erDiagram",
    "classDiagram",
    "stateDiagram-v2",
    "stateDiagram",
    "C4Context",
    "block-beta",
)

# An edge of some kind: --> --- -.-> ==> -->|label| >|
_EDGE = re.compile(r"(-{2,}>|-{3,}|-\.->|={2,}>|--\|)")

# A fence the model wrapped around its own answer, which happens often enough
# that stripping it is cheaper than re-prompting.
_FENCE = re.compile(r"^\s*```(?:mermaid)?\s*\n(.*?)\n?\s*```\s*$", re.S)

# Mermaid needs these balanced; an unbalanced one is nearly always a truncated
# generation, which renders as a parse error.
_PAIRS = (("[", "]"), ("(", ")"), ("{", "}"))

MAX_LINES = 60


def clean(text: str | None, *, where: str = "diagram") -> str | None:
    """Return usable mermaid source, or ``None`` if it is not a diagram.

    ``where`` names the caller in the warning, so a rejected diagram can be
    traced back to the document that wanted it.
    """
    if not text or not text.strip():
        return None

    source = text.strip()

    # The model was asked for bare source but often returns it fenced, and a
    # fence inside our fence breaks the block.
    match = _FENCE.match(source)
    if match:
        source = match.group(1).strip()
    if not source:
        return None

    lines = [line for line in source.splitlines() if line.strip()]
    if not lines:
        return None

    header = lines[0].strip()
    if not header.startswith(DIAGRAM_TYPES):
        logger.warning(
            "mermaid (%s): dropped, first line is not a diagram type: %.60r",
            where, header,
        )
        return None

    # A header and nothing else is a diagram of nothing.
    if len(lines) < 2:
        logger.warning("mermaid (%s): dropped, no body under %r", where, header)
        return None

    body = "\n".join(lines[1:])

    # Sequence and ER diagrams use their own arrow syntax, so the edge check
    # only applies to the flow types where "-->" is the whole vocabulary.
    if header.startswith(("flowchart", "graph")) and not _EDGE.search(body):
        logger.warning(
            "mermaid (%s): dropped, %r has no edges -- nodes with nothing "
            "between them is a list, not a diagram",
            where, header,
        )
        return None

    for opener, closer in _PAIRS:
        if source.count(opener) != source.count(closer):
            logger.warning(
                "mermaid (%s): dropped, unbalanced %s%s -- likely truncated",
                where, opener, closer,
            )
            return None

    if len(lines) > MAX_LINES:
        logger.warning(
            "mermaid (%s): dropped, %d lines is past the %d-line cap -- a "
            "diagram nobody can read is not worth the space",
            where, len(lines), MAX_LINES,
        )
        return None

    return source


def fence(source: str | None) -> str:
    """Wrap validated source in a mermaid code fence. Empty string for ``None``.

    Callers concatenate the result straight into Markdown, so returning "" for
    a missing diagram means the section simply has no picture in it rather than
    an empty fence.
    """
    return f"```mermaid\n{source}\n```" if source else ""
