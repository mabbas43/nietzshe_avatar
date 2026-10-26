"""Client for the Tavily MCP server.

The one thing in this system that needs the open web. Everything else the
pipeline knows -- the rate card, the case studies, the CRM -- is ours and lives
in ``/mcp_servers``; what a lead's market looks like, who else builds this, and
what a vendor's product actually does are not.

Tavily runs an MCP server, so this is a client rather than a wrapper over a REST
API: the same protocol the rest of the project's tooling speaks, and the server
is swappable for any other MCP search server exposing the same tool names.

Two transports, both configured by environment:

* **http** (default) -- Tavily's hosted server at ``TAVILY_MCP_URL``. The key
  travels as the ``tavilyApiKey`` query parameter, which is what that endpoint
  authenticates with. Nothing to install.
* **stdio** -- clear ``TAVILY_MCP_URL`` and we start ``npx tavily-mcp``
  ourselves and talk to it over its pipes. Needs Node on the host.

With ``TAVILY_SEARCH_ENABLED=false`` or no API key, every call raises
:class:`TavilySearchError` rather than silently returning nothing, so a caller
cannot mistake "not configured" for "no results".

Not on the live-call path. Search is seconds of latency and a paid query per
call; the voice interview stays brain-offline, and everything analytical happens
once the call is over.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from fastmcp import Client
from fastmcp.client.transports import ClientTransport, StdioTransport, StreamableHttpTransport

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

WEB_SEARCH = "tavily_search"
EXTRACT = "tavily_extract"

# Tavily splits "news" out of general web results as a topic on the same tool,
# rather than exposing a second one.
GENERAL = "general"
NEWS = "news"


class TavilySearchError(RuntimeError):
    """Search is unconfigured, or the server refused us."""


@dataclass(frozen=True)
class SearchResult:
    """One hit, flattened to the four fields anything downstream actually uses."""

    title: str
    url: str
    description: str = ""
    age: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def as_dict(self) -> dict[str, Any]:
        out = {"title": self.title, "url": self.url, "description": self.description}
        if self.age:
            out["age"] = self.age
        return out

    def __str__(self) -> str:
        age = f" ({self.age})" if self.age else ""
        return f"{self.title}{age}\n  {self.url}\n  {self.description}".rstrip()


class TavilySearchClient:
    """Talks to the Tavily MCP server.

    Async-first, because the MCP session is. :func:`search` is the synchronous
    door for callers that are not -- the LangGraph nodes, a shell.

    Usable as an async context manager to hold one session across several
    searches, which is worth doing for a stdio server: each ``with`` block
    otherwise spawns a fresh ``npx`` process.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: ClientTransport | Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        # An injected transport (or an in-process FastMCP server) is what the
        # tests use, and it skips the configuration check on purpose.
        self._transport = transport
        self._client: Client | None = None

    # -- configuration -----------------------------------------------------

    def _build_transport(self) -> ClientTransport | Any:
        if self._transport is not None:
            return self._transport

        settings = self.settings
        if not settings.tavily_search_enabled:
            raise TavilySearchError("TAVILY_SEARCH_ENABLED is off")
        if not settings.tavily_api_key:
            raise TavilySearchError(
                "TAVILY_API_KEY is not set, and the Tavily MCP server refuses "
                "to answer without one"
            )

        if settings.tavily_mcp_url:
            return StreamableHttpTransport(
                _with_api_key(settings.tavily_mcp_url, settings.tavily_api_key)
            )

        command, *args = settings.tavily_mcp_command.split()
        return StdioTransport(
            command=command,
            args=[*args, *settings.tavily_mcp_args.split()],
            env={"TAVILY_API_KEY": settings.tavily_api_key},
            # One process for the life of the client rather than one per call.
            keep_alive=True,
        )

    # -- lifecycle ---------------------------------------------------------

    async def __aenter__(self) -> TavilySearchClient:
        self._client = Client(
            self._build_transport(), timeout=self.settings.tavily_search_timeout
        )
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.__aexit__(*exc)

    # -- searching ---------------------------------------------------------

    async def web_search(
        self,
        query: str,
        *,
        count: int | None = None,
        time_range: str | None = None,
        country: str | None = None,
        search_depth: str | None = None,
    ) -> list[SearchResult]:
        """Web results for a query.

        ``time_range`` takes Tavily's words: day, week, month or year.
        """
        arguments: dict[str, Any] = {
            "query": query,
            "max_results": count or self.settings.tavily_search_count,
            "topic": GENERAL,
            "search_depth": search_depth or self.settings.tavily_search_depth,
        }
        if time_range:
            arguments["time_range"] = time_range
        if country:
            arguments["country"] = country
        return _to_results(await self._call(WEB_SEARCH, arguments))

    async def news_search(
        self, query: str, *, count: int | None = None, time_range: str = "month"
    ) -> list[SearchResult]:
        """Recent news. Defaults to the past month -- older news is just the web."""
        return _to_results(await self._call(WEB_SEARCH, {
            "query": query,
            "max_results": count or self.settings.tavily_search_count,
            "topic": NEWS,
            "time_range": time_range,
            "search_depth": self.settings.tavily_search_depth,
        }))

    async def llm_context(self, query: str, *, count: int | None = None) -> str:
        """Cleaned page content for a query, as prose ready to go in a prompt.

        Tavily answers a search with the relevant passage of each page already
        extracted, so this is that -- an advanced-depth search, rendered as
        titled blocks -- rather than a list of links needing a scraping step in
        between. Falls back to Tavily's own ``answer`` when it supplies one.
        """
        payload = await self._call(WEB_SEARCH, {
            "query": query,
            "max_results": count or self.settings.tavily_search_count,
            "topic": GENERAL,
            "search_depth": "advanced",
        })

        if isinstance(payload, str):
            return payload.strip()

        answer = payload.get("answer") if isinstance(payload, dict) else None
        blocks = [str(answer).strip()] if answer else []
        for result in _to_results(payload):
            if not result.description:
                continue
            blocks.append(f"## {result.title or result.url}\n{result.url}\n\n{result.description}")

        return "\n\n".join(blocks).strip() or json.dumps(payload, indent=2)

    async def extract(self, urls: list[str] | str, *, fmt: str = "markdown") -> Any:
        """Full page content for URLs a search turned up."""
        return await self._call(EXTRACT, {
            "urls": [urls] if isinstance(urls, str) else list(urls),
            "format": fmt,
        })

    async def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        """Call one tool, opening a session if the caller did not."""
        if self._client is None:
            async with self:
                return await self._call(tool, arguments)

        logger.info("tavily: %s %r", tool, arguments.get("query") or arguments.get("urls"))
        try:
            result = await self._client.call_tool(tool, arguments)
        except Exception as exc:
            raise TavilySearchError(f"{tool} failed: {exc}") from exc

        return _unpack(result)


# --- synchronous door -----------------------------------------------------


def search(query: str, *, count: int | None = None, **kwargs: Any) -> list[SearchResult]:
    """Blocking web search, for callers that are not async (the pipeline, a shell).

    Raises :class:`TavilySearchError` when search is not configured -- never an
    empty list, which would read as "nothing found".
    """
    async def run() -> list[SearchResult]:
        async with TavilySearchClient() as client:
            return await client.web_search(query, count=count, **kwargs)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run())
    raise TavilySearchError(
        "search() is blocking and was called from a running event loop; "
        "await TavilySearchClient().web_search(...) instead"
    )


# --- payload handling -----------------------------------------------------


def _with_api_key(url: str, api_key: str) -> str:
    """Put the key in the query string, which is how the hosted server reads it.

    Left alone if the configured URL already carries one, so a self-hosted
    server behind its own auth is not second-guessed.
    """
    parts = urlparse(url)
    query = parse_qs(parts.query)
    if "tavilyApiKey" in query:
        return url
    query["tavilyApiKey"] = [api_key]
    return urlunparse(parts._replace(query=urlencode(query, doseq=True)))


def _unpack(result: Any) -> Any:
    """Get the useful payload out of an MCP tool result.

    Servers answer in whichever of three shapes they prefer -- structured
    content, a JSON string in a text block, or prose -- and all three are
    legitimate. Take them in that order.
    """
    structured = getattr(result, "structured_content", None) or getattr(result, "data", None)
    if structured not in (None, {}):
        # A tool whose return type is not an object is wrapped: MCP's structured
        # content is always an object, so a scalar arrives as {"result": ...}.
        # Unwrap it, or a server that answers in prose looks like a dict here.
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured

    texts = [
        block.text for block in getattr(result, "content", []) or []
        if getattr(block, "text", None)
    ]
    if not texts:
        return []

    joined = "\n".join(texts)
    try:
        return json.loads(joined)
    except json.JSONDecodeError:
        return joined


def _to_results(payload: Any) -> list[SearchResult]:
    """Normalise whatever came back into :class:`SearchResult` objects.

    Tavily nests hits under ``results``; other search servers return a bare
    list or nest one level deeper. Anything genuinely unparseable comes back as
    a single result carrying the text, because losing the answer is worse than
    an odd shape.
    """
    if isinstance(payload, str):
        return [SearchResult(title="(unstructured result)", url="", description=payload)]

    if isinstance(payload, dict):
        for key in ("results", "web", "data", "items"):
            nested = payload.get(key)
            if isinstance(nested, dict):
                nested = nested.get("results")
            if isinstance(nested, list):
                payload = nested
                break
        else:
            payload = [payload]

    if not isinstance(payload, list):
        return []

    results: list[SearchResult] = []
    for item in payload:
        if not isinstance(item, dict):
            results.append(SearchResult(title=str(item), url=""))
            continue
        results.append(
            SearchResult(
                title=str(item.get("title") or item.get("name") or "").strip(),
                url=str(item.get("url") or item.get("link") or "").strip(),
                # Tavily calls the extracted passage "content"; the other names
                # keep a different MCP search server working unchanged.
                description=_clean(
                    item.get("content")
                    or item.get("description")
                    or item.get("snippet")
                    or item.get("summary")
                    or ""
                ),
                age=item.get("published_date") or item.get("age") or item.get("page_age"),
                extra=item,
            )
        )
    return results


def _clean(text: Any) -> str:
    """Search servers mark matched terms up. The tags are noise in a prompt."""
    return (
        str(text)
        .replace("<strong>", "")
        .replace("</strong>", "")
        .replace("<em>", "")
        .replace("</em>", "")
        .strip()
    )


# --- cli ------------------------------------------------------------------


def _main() -> int:
    """``python -m app.integrations.tavily_search "who else builds X"``"""
    import sys

    args = sys.argv[1:]
    if not args:
        print(__doc__)
        print("usage: python -m app.integrations.tavily_search [--news|--context] <query>")
        return 2

    mode = "web"
    if args[0] in {"--news", "--context"}:
        mode = args.pop(0).lstrip("-")

    query = " ".join(args)

    async def run() -> int:
        async with TavilySearchClient() as client:
            if mode == "context":
                print(await client.llm_context(query))
                return 0
            results = (
                await client.news_search(query) if mode == "news"
                else await client.web_search(query)
            )
            if not results:
                print("no results")
                return 1
            for index, result in enumerate(results, 1):
                print(f"{index}. {result}\n")
            return 0

    try:
        return asyncio.run(run())
    except TavilySearchError as exc:
        print(f"search unavailable: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
