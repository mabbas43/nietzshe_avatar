"""The tools the pipeline calls.

These are thin in-process wrappers over ``mcp_servers/store.py`` and
``mcp_servers/notify.py`` -- the same code the FastMCP servers expose. The
pipeline calls them directly rather than over stdio, because a background task
should not be spawning a subprocess per node; an external MCP client gets the
identical data by running the servers in ``/mcp_servers``.

Signatures match the MCP tools they mirror, so swapping to a real MCP transport
via ``langchain-mcp-adapters`` stays an import change rather than a rewrite.
"""

from __future__ import annotations

from mcp_servers import store
from mcp_servers.notify import send_handoff

# --- portfolio ------------------------------------------------------------


def portfolio_search(query: str, limit: int = 3) -> list[dict]:
    """Find past projects relevant to a lead's problem."""
    return store.search_case_studies(query, limit)


def portfolio_rate_card() -> dict:
    """The day rate band and the contingency applied to the high end.

    Read from ``data/rate_card.json`` -- these numbers own the price arithmetic
    in ``graph/nodes.py:price``.
    """
    return store.rate_card()


# --- crm ------------------------------------------------------------------


def crm_get_lead(lead_id: str) -> dict:
    """Fetch a lead record from Postgres."""
    from mcp_servers.crm import get_lead

    return get_lead(lead_id)


# --- notify ---------------------------------------------------------------


def notify_send_handoff(lead_id: str, summary: str) -> dict:
    """Push the approve/reject package to the operator."""
    return send_handoff(lead_id=lead_id, summary=summary)
