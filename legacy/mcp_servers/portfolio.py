"""Portfolio MCP server -- past work, case studies, the rate card.

    uv run python -m mcp_servers.portfolio

Reads the same data as the in-process calls in ``graph/tools.py`` (see
``mcp_servers/store.py``), so an external MCP client and the pipeline can never
quote different numbers.
"""

from fastmcp import FastMCP

from mcp_servers import store

mcp = FastMCP("portfolio")


@mcp.tool
def search_case_studies(query: str, limit: int = 3) -> list[dict]:
    """Find past projects relevant to a lead's problem.

    Ranked by tag and keyword overlap. Used as evidence for the fit score and
    cited by name in the PRD's architecture section.
    """
    return store.search_case_studies(query, limit)


@mcp.tool
def list_case_studies() -> list[dict]:
    """Every past project on file."""
    return store.case_studies()


@mcp.tool
def rate_card() -> dict:
    """The day rate band, the contingency on the high end, and the floor.

    Every price the system quotes is computed from these numbers.
    """
    return store.rate_card()


if __name__ == "__main__":
    mcp.run()
