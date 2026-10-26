"""The data behind the MCP tools.

One module so the FastMCP servers and ``graph/tools.py`` cannot drift: the
pipeline's in-process calls and an external MCP client read exactly the same
rate card and portfolio.

The commercial figures live in ``data/*.json`` rather than in code, because
they are the operator's numbers to set and they change without a deploy.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))

_cache: dict[str, Any] = {}
_lock = threading.Lock()


def _load(name: str) -> dict[str, Any]:
    """Read and memoise one JSON file. Never raises -- a missing file is empty."""
    with _lock:
        if name in _cache:
            return _cache[name]

        path = DATA_DIR / f"{name}.json"
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            logger.error("data file %s is missing; using an empty payload", path)
            data = {}
        except ValueError as exc:
            logger.error("data file %s is not valid JSON (%s); using empty", path, exc)
            data = {}

        _cache[name] = data
        return data


def reload() -> None:
    """Drop the cache so an edited data file is picked up without a restart."""
    with _lock:
        _cache.clear()


# --- portfolio ------------------------------------------------------------


def rate_card() -> dict[str, Any]:
    """Day rate band, contingency and floor. Drives every price the system quotes."""
    data = _load("rate_card")
    return {
        "currency": data.get("currency", "USD"),
        "day_rate_low": data.get("day_rate_low", 1200),
        "day_rate_high": data.get("day_rate_high", 1600),
        "contingency": data.get("contingency", 0.15),
        "minimum_engagement": data.get("minimum_engagement", 12000),
    }


def rate_card_reviewed() -> bool:
    """Has a human confirmed the rate card is real? Checked at startup."""
    return bool(_load("rate_card").get("reviewed", False))


def case_studies() -> list[dict[str, Any]]:
    return list(_load("case_studies").get("case_studies", []))


def case_studies_reviewed() -> bool:
    return bool(_load("case_studies").get("reviewed", False))


def search_case_studies(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Rank past projects by tag and keyword overlap with a lead's problem."""
    terms = _words(query)

    def score(case: dict[str, Any]) -> int:
        hay = set(case.get("tags", [])) | _words(
            f"{case.get('title', '')} {case.get('summary', '')}"
        )
        return len(terms & hay)

    return sorted(case_studies(), key=score, reverse=True)[:limit]


def _words(text: str) -> set[str]:
    return {w.strip(".,;:()").lower() for w in text.split() if len(w) > 3}
