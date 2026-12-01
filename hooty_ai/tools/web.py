"""Web search (Brave, with DuckDuckGo fallback) and webpage reading."""

from __future__ import annotations

import logging
import re
import warnings

import httpx

from .base import ToolContext, tool

log = logging.getLogger(__name__)

TIMEOUT = 10

# duckduckgo_search pulls in urllib3, which warns about optional SOCKS proxy support
# that Hooty never uses. Hide just that warning so the logs stay readable.
warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

try:
    from duckduckgo_search import DDGS
except ImportError:  # optional dependency
    DDGS = None

try:
    import trafilatura
except ImportError:  # optional dependency
    trafilatura = None


def _search_enabled(ctx: ToolContext) -> bool:
    return bool(ctx.settings.get("search", "enabled"))


@tool(
    "Search the web for current information. Use for questions about recent events, "
    "facts, news, prices, or anything needing up-to-date info.",
    params={
        "query": {"type": "string", "description": "The search query"},
        "num_results": {"type": "integer", "description": "Number of results (default 5, max 10)"},
    },
    required=("query",),
    enabled_if=_search_enabled,
)
def web_search(ctx: ToolContext, query: str, num_results: int = 5) -> str:
    num_results = max(1, min(num_results or 5, 10))
    api_key = ctx.settings.get("search", "brave_api_key")
    results, source = (_brave_search(query, num_results, api_key), "Brave Search")
    if results is None:
        results, source = _ddg_search(query, num_results), "DuckDuckGo"
    if results is None:
        return "[Web search unavailable: no Brave API key and DuckDuckGo failed.]"
    if not results:
        return f'[No results found for: "{query}"]'
    lines = [f'Web search results for "{query}" (via {source}):\n']
    for i, r in enumerate(results, 1):
        lines += [f"{i}. {r['title']}", f"   URL: {r['url']}", f"   {r['snippet']}", ""]
    return "\n".join(lines)


@tool(
    "Fetch a webpage URL and extract its readable text content. Use when the user shares "
    "a URL and wants to know what it says, or to get details from a specific page.",
    params={
        "url": {"type": "string", "description": "The URL to fetch"},
        "max_chars": {"type": "integer", "description": "Max characters to return (default 5000)"},
    },
    required=("url",),
)
def read_webpage(ctx: ToolContext, url: str, max_chars: int = 5000) -> str:
    max_chars = max(500, min(max_chars or 5000, 10000))
    if not url.startswith(("http://", "https://")):
        return f"[Invalid URL: {url}]"
    try:
        response = httpx.get(
            url, timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": "hooty-ai"}
        )
        response.raise_for_status()
    except httpx.HTTPError as e:
        return f"[Failed to fetch URL: {url} — {e}]"

    text = None
    if trafilatura is not None:
        try:
            text = trafilatura.extract(response.text, include_comments=False, include_tables=True)
        except Exception as e:  # noqa: BLE001 - third-party parser; fall back to tag stripping
            log.warning("trafilatura failed for %s: %s", url, e)
    if not text:
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text)).strip()
    if not text:
        return f"[No readable content extracted from: {url}]"
    return f"Content from {url}:\n\n{text[:max_chars]}"


def _brave_search(query: str, num_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        response = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": num_results},
            headers={"Accept": "application/json", "X-Subscription-Token": api_key},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Brave search failed: %s", e)
        return None
    return [
        {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": r.get("description", "")}
        for r in data.get("web", {}).get("results", [])[:num_results]
    ]


def _ddg_search(query: str, num_results: int) -> list[dict] | None:
    if DDGS is None:
        return None
    try:
        raw = list(DDGS().text(query, max_results=num_results))
    except Exception as e:  # noqa: BLE001 - third-party scraper raises many error types
        log.warning("DuckDuckGo search failed: %s", e)
        return None
    return [
        {"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
        for r in raw
    ]
