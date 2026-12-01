"""Web search tool: Brave Search API with DDG fallback + content extraction."""
from __future__ import annotations

import json
import urllib.request
import urllib.parse
from typing import Optional

from config import BRAVE_API_KEY

# Try importing trafilatura for content extraction
try:
    import trafilatura
    _TRAFILATURA = True
except ImportError:
    _TRAFILATURA = False

# Try importing DDG as fallback
try:
    from ddgs import DDGS as _DDGS
    _DDG_AVAILABLE = True
except ImportError:
    _DDG_AVAILABLE = False

WEB_SEARCH_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the web for current information. Returns search results with titles, snippets, and extracted page content for the top results. Use for questions about recent events, facts, news, or anything that needs up-to-date information.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query",
                },
                "num_results": {
                    "type": "integer",
                    "description": "Number of results to return (default: 5, max: 10)",
                },
            },
            "required": ["query"],
        },
    },
}


def _brave_search(query: str, num_results: int = 5) -> Optional[list[dict]]:
    """Search using Brave Search API. Returns None if unavailable."""
    if not BRAVE_API_KEY:
        return None
    try:
        params = urllib.parse.urlencode({
            "q": query,
            "count": min(num_results, 20),
        })
        req = urllib.request.Request(
            f"https://api.search.brave.com/res/v1/web/search?{params}",
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "X-Subscription-Token": BRAVE_API_KEY,
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        results = []
        for r in data.get("web", {}).get("results", [])[:num_results]:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("description", ""),
            })
        return results
    except Exception:
        return None


def _ddg_search(query: str, num_results: int = 5) -> Optional[list[dict]]:
    """Search using DuckDuckGo as fallback."""
    if not _DDG_AVAILABLE:
        return None
    try:
        raw = list(_DDGS().text(query, max_results=num_results))
        results = []
        for r in raw:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("href", ""),
                "snippet": r.get("body", ""),
            })
        return results
    except Exception:
        return None


def _extract_page_content(url: str, max_chars: int = 3000) -> str:
    """Extract readable text from a URL using trafilatura."""
    if not _TRAFILATURA:
        return ""
    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return ""
        text = trafilatura.extract(downloaded, include_comments=False,
                                   include_tables=True, no_fallback=False)
        if text:
            return text[:max_chars]
    except Exception:
        pass
    return ""


def web_search(query: str, num_results: int = 5) -> str:
    """Search the web and return results with optional content extraction."""
    num_results = max(1, min(num_results or 5, 10))

    # Try Brave first, fall back to DDG
    results = _brave_search(query, num_results)
    source = "Brave Search"
    if results is None:
        results = _ddg_search(query, num_results)
        source = "DuckDuckGo"
    if results is None:
        return f'[Web search unavailable. Neither Brave Search API nor DuckDuckGo are configured/working.]'
    if not results:
        return f'[No results found for: "{query}"]'

    # Extract content from top 2-3 results
    lines = [f'Web search results for "{query}" (via {source}):\n']
    extract_count = min(3, len(results))

    for i, r in enumerate(results, 1):
        lines.append(f"{i}. **{r['title']}**")
        lines.append(f"   URL: {r['url']}")
        lines.append(f"   {r['snippet']}")

        # Extract full page content for top results
        if i <= extract_count and r.get("url"):
            content = _extract_page_content(r["url"])
            if content:
                # Truncate and add
                lines.append(f"\n   --- Extracted content from {r['title']} ---")
                lines.append(f"   {content[:2000]}")
                lines.append(f"   --- End extracted content ---\n")
        lines.append("")

    return "\n".join(lines)
