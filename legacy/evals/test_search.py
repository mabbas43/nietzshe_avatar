"""Acceptance test for the Tavily Search MCP client.

    uv run python -m evals.test_search

Runs against an in-process MCP server standing in for Tavily's, so it needs no
API key, no Node, and no network. What is under test is the client: the
transport wiring, the tool arguments we send, and -- most of it -- the
normalising of whatever shape a search server answers in.

Touches no database.
"""

from __future__ import annotations

from fastmcp import FastMCP

RULE = "=" * 74
_checks: list[tuple[str, bool, str]] = []


def check(name: str, passed: bool, detail: str = "") -> None:
    _checks.append((name, passed, detail))
    print(f"  {'PASS' if passed else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")


# --- a stand-in for Tavily's server ---------------------------------------

CALLS: list[tuple[str, dict]] = []

fake = FastMCP("fake-tavily")

HITS = [
    {
        "title": "Northwind Logistics",
        "url": "https://example.com/northwind",
        # Tavily calls the extracted passage "content", not "description".
        "content": "A <strong>wholesale</strong> distributor in the north.",
        "published_date": "2 days ago",
        "score": 0.91,
    },
    {
        "title": "Order automation, compared",
        "url": "https://example.com/compare",
        "content": "Nine tools that read orders out of email.",
        "score": 0.72,
    },
]

NEWS_HIT = {
    "title": "Distributor raises Series B",
    "url": "https://example.com/news",
    "content": "The round closed in March.",
}


@fake.tool(name="tavily_search")
def tavily_search(
    query: str,
    max_results: int = 5,
    topic: str = "general",
    search_depth: str = "basic",
    time_range: str | None = None,
    country: str | None = None,
) -> dict:
    """Tavily's real shape: hits under `results`, the passage under `content`."""
    CALLS.append(("tavily_search", {
        "query": query, "max_results": max_results, "topic": topic,
        "search_depth": search_depth, "time_range": time_range, "country": country,
    }))
    if topic == "news":
        return {"query": query, "answer": None, "results": [NEWS_HIT][:max_results]}
    return {"query": query, "answer": None, "results": HITS[:max_results]}


# --- the run --------------------------------------------------------------


def main() -> int:
    import asyncio

    from app.config import Settings
    from app.integrations.tavily_search import TavilySearchClient, TavilySearchError

    print(f"{RULE}\n1. UNCONFIGURED REFUSES, IT DOES NOT RETURN NOTHING\n{RULE}")
    for label, settings in (
        ("search switched off", Settings(tavily_search_enabled=False, tavily_api_key="k")),
        ("no api key", Settings(tavily_search_enabled=True, tavily_api_key="")),
    ):
        try:
            asyncio.run(_web(TavilySearchClient(settings), "anything"))
            check(label, False, "no error raised")
        except TavilySearchError as exc:
            check(label, True, str(exc)[:60])

    print(f"\n{RULE}\n2. A SEARCH, END TO END\n{RULE}")
    client = TavilySearchClient(Settings(), transport=fake)
    results = asyncio.run(_web(client, "wholesale order automation"))

    check("results returned", len(results) == 2, f"{len(results)}")
    check("results list unwrapped", results[0].title == "Northwind Logistics",
          results[0].title)
    check("url kept", results[0].url == "https://example.com/northwind")
    check("Tavily's `content` read as the description",
          results[0].description == "A wholesale distributor in the north.",
          results[0].description)
    check("markup stripped", "<strong>" not in results[0].description)
    check("published_date kept as age", results[0].age == "2 days ago", str(results[0].age))
    check("age absent is None", results[1].age is None)
    check("the query reached the server", CALLS[-1][1]["query"] == "wholesale order automation")
    check("max_results defaulted from settings", CALLS[-1][1]["max_results"] == 5,
          str(CALLS[-1][1]["max_results"]))
    check("web search asks for the general topic", CALLS[-1][1]["topic"] == "general",
          CALLS[-1][1]["topic"])

    print(f"\n{RULE}\n3. ARGUMENTS WE PASS THROUGH\n{RULE}")
    asyncio.run(_web(client, "recent", count=1, time_range="week", country="GB"))
    sent = CALLS[-1][1]
    check("count, time_range and country sent",
          sent["max_results"] == 1 and sent["time_range"] == "week" and sent["country"] == "GB",
          str(sent))
    check("search depth comes from settings", sent["search_depth"] == "basic",
          sent["search_depth"])
    check("count is honoured by the server, not just sent",
          len(asyncio.run(_web(client, "one please", count=1))) == 1)

    print(f"\n{RULE}\n4. NEWS AND LLM CONTEXT\n{RULE}")

    async def others():
        async with TavilySearchClient(Settings(), transport=fake) as session:
            news = await session.news_search("distributor funding")
            context = await session.llm_context("how distributors handle orders")
            return news, context

    news, context = asyncio.run(others())
    check("news search returns results", len(news) == 1, news[0].title if news else "")
    news_call = [c for c in CALLS if c[1].get("topic") == "news"][-1][1]
    check("news is the same tool with topic=news", news_call["topic"] == "news")
    check("news defaults to the past month", news_call["time_range"] == "month",
          str(news_call["time_range"]))
    check("llm_context comes back as prose, not JSON",
          "Northwind Logistics" in context and not context.startswith("{"),
          context[:48].replace("\n", " "))
    check("llm_context digs deeper",
          [c for c in CALLS if c[1]["query"].startswith("how distributors")][-1][1]
          ["search_depth"] == "advanced")

    print(f"\n{RULE}\n5. ONE SESSION, SEVERAL SEARCHES\n{RULE}")

    async def reused():
        async with TavilySearchClient(Settings(), transport=fake) as session:
            first = await session.web_search("one")
            second = await session.web_search("two")
            return first, second

    first, second = asyncio.run(reused())
    check("both searches answered inside one session",
          len(first) == 2 and len(second) == 2)

    print(f"\n{RULE}\n6. AN ODD SERVER STILL GETS ITS ANSWER THROUGH\n{RULE}")
    odd = FastMCP("odd-server")

    @odd.tool(name="tavily_search")
    def _odd(query: str, max_results: int = 5, topic: str = "general",
             search_depth: str = "basic") -> str:
        return "no structure here, just prose"

    results = asyncio.run(_web(TavilySearchClient(Settings(), transport=odd), "x"))
    check("prose is kept rather than dropped",
          len(results) == 1 and "just prose" in results[0].description,
          results[0].description if results else "nothing")

    print(f"\n{RULE}\n7. THE KEY IS PUT WHERE THE HOSTED SERVER READS IT\n{RULE}")
    from app.integrations.tavily_search import _with_api_key

    url = _with_api_key("https://mcp.tavily.com/mcp/", "tvly-secret")
    check("key added to the query string", "tavilyApiKey=tvly-secret" in url, url)
    already = _with_api_key("https://self.hosted/mcp?tavilyApiKey=mine", "other")
    check("an existing key is left alone", already.endswith("tavilyApiKey=mine"), already)

    failed = [c for c in _checks if not c[1]]
    print(f"\n{RULE}\nSUMMARY\n{RULE}")
    print(f"  {len(_checks) - len(failed)}/{len(_checks)} checks passed")
    for name, _, detail in failed:
        print(f"    FAIL {name} {detail}")
    print(RULE)
    print("All checks passed." if not failed else f"{len(failed)} check(s) failed.")
    return 1 if failed else 0


async def _web(client, query: str, **kwargs):
    return await client.web_search(query, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
