"""
Free web search and fetch tools — NO API key required.

``web_search`` tries several key-free providers until one returns results:
  1. DuckDuckGo HTML endpoint (html.duckduckgo.com)
  2. DuckDuckGo Lite endpoint (lite.duckduckgo.com)
  3. DuckDuckGo through the optional ``ddgs`` / ``duckduckgo_search`` package
  4. Bing public results page
  5. Wikipedia OpenSearch API (last-resort fallback)

Everything goes through plain ``requests`` + ``BeautifulSoup`` (already in
requirements.txt), so no account, token, or paid API is ever needed.
"""
from __future__ import annotations

import logging
import urllib.parse
from typing import Callable, Iterable

import requests
from bs4 import BeautifulSoup

from agent.tools.registry import Tool, ToolRegistry
from app.config import get_config

logger = logging.getLogger(__name__)

MAX_FETCH_CHARS = 8000
MAX_SEARCH_RESULTS = 10
REQUEST_TIMEOUT = 12


def _cfg_int(key: str, default: int, minimum: int, maximum: int) -> int:
    """Read an integer setting, clamped to a safe range."""
    try:
        value = int(get_config().get_int(key, default))
    except Exception:  # noqa: BLE001
        value = default
    return max(minimum, min(maximum, value))


def _request_timeout() -> int:
    return _cfg_int("web_request_timeout", REQUEST_TIMEOUT, 3, 120)


def _configured_engine() -> str:
    try:
        engine = str(get_config().get("search_engine", "duckduckgo") or "duckduckgo")
    except Exception:  # noqa: BLE001
        engine = "duckduckgo"
    engine = engine.strip().lower()
    return engine if engine in ("duckduckgo", "bing", "wikipedia") else "duckduckgo"


def _ordered_providers() -> tuple[tuple[str, Callable[[str, int], list[dict]]], ...]:
    """Order the configured provider list by the user's preferred search engine."""
    engine = _configured_engine()

    def _rank(item: tuple[str, Callable[[str, int], list[dict]]]) -> int:
        name = item[0].lower()
        if engine == "bing":
            return 0 if "bing" in name else (1 if "duckduckgo" in name else 2)
        if engine == "wikipedia":
            return 0 if "wikipedia" in name else (1 if "duckduckgo" in name else 2)
        return 0 if "duckduckgo" in name else (1 if "bing" in name else 2)

    return tuple(sorted(_PROVIDERS, key=_rank))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
}


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _unwrap_ddg_href(href: str) -> str:
    """Turn DuckDuckGo redirect links (/l/?uddg=...) into the real URL."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    try:
        parsed = urllib.parse.urlparse(href)
    except ValueError:
        return href
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        target = (qs.get("uddg") or [""])[0]
        if target:
            return urllib.parse.unquote(target)
    return href


def _parse_ddg_html(html: str, max_results: int = 5) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[dict] = []
    for node in soup.select(".result"):
        link = node.select_one("a.result__a") or node.select_one("a[href]")
        if not link:
            continue
        href = _unwrap_ddg_href(link.get("href", ""))
        title = _clean(link.get_text(" ", strip=True))
        if not title or not href:
            continue
        snippet_node = node.select_one(".result__snippet")
        body = _clean(snippet_node.get_text(" ", strip=True)) if snippet_node else ""
        results.append({"title": title, "href": href, "body": body})
        if len(results) >= max_results:
            break
    return results


def _parse_ddg_lite(html: str, max_results: int = 5) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[dict] = []
    for link in soup.select("a.result-link"):
        href = _unwrap_ddg_href(link.get("href", ""))
        title = _clean(link.get_text(" ", strip=True))
        if not title or not href:
            continue
        body = ""
        row = link.find_parent("tr")
        if row is not None:
            sib = row.find_next_sibling("tr")
            for _ in range(3):
                if sib is None:
                    break
                snip = sib.select_one(".result-snippet")
                if snip:
                    body = _clean(snip.get_text(" ", strip=True))
                    break
                sib = sib.find_next_sibling("tr")
        results.append({"title": title, "href": href, "body": body})
        if len(results) >= max_results:
            break
    return results


def _parse_bing_html(html: str, max_results: int = 5) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[dict] = []
    for node in soup.select("li.b_algo"):
        link = node.select_one("h2 a[href]") or node.select_one("a[href]")
        if not link:
            continue
        href = link.get("href", "")
        title = _clean(link.get_text(" ", strip=True))
        if not title or not href.startswith(("http://", "https://")):
            continue
        snip = node.select_one(".b_caption p") or node.select_one(".b_snippet") or node.select_one("p")
        body = _clean(snip.get_text(" ", strip=True)) if snip else ""
        results.append({"title": title, "href": href, "body": body})
        if len(results) >= max_results:
            break
    return results


# ── provider implementations ─────────────────────────────────────────────
def _search_ddg_html(query: str, max_results: int) -> list[dict]:
    r = requests.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        headers=HEADERS,
        timeout=_request_timeout(),
    )
    r.raise_for_status()
    return _parse_ddg_html(r.text, max_results)


def _search_ddg_lite(query: str, max_results: int) -> list[dict]:
    r = requests.get(
        "https://lite.duckduckgo.com/lite/",
        params={"q": query},
        headers=HEADERS,
        timeout=_request_timeout(),
    )
    r.raise_for_status()
    return _parse_ddg_lite(r.text, max_results)


def _search_ddgs_package(query: str, max_results: int) -> list[dict]:
    DDGS = None
    try:
        from ddgs import DDGS  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        try:
            from duckduckgo_search import DDGS  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return []
    if DDGS is None:
        return []
    results: list[dict] = []
    with DDGS() as ddgs:
        for item in ddgs.text(query, max_results=max_results):
            results.append({
                "title": _clean(str(item.get("title", ""))),
                "href": str(item.get("href", "")),
                "body": _clean(str(item.get("body", ""))),
            })
    return results[:max_results]


def _search_bing(query: str, max_results: int) -> list[dict]:
    r = requests.get(
        "https://www.bing.com/search",
        params={"q": query, "setlang": "en"},
        headers=HEADERS,
        timeout=_request_timeout(),
    )
    r.raise_for_status()
    return _parse_bing_html(r.text, max_results)


def _search_wikipedia(query: str, max_results: int) -> list[dict]:
    r = requests.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "opensearch",
            "search": query,
            "limit": max_results,
            "namespace": 0,
            "format": "json",
        },
        headers=HEADERS,
        timeout=_request_timeout(),
    )
    r.raise_for_status()
    data = r.json()
    titles = data[1] if len(data) > 1 else []
    descriptions = data[2] if len(data) > 2 else []
    urls = data[3] if len(data) > 3 else []
    results: list[dict] = []
    for i, title in enumerate(titles[:max_results]):
        results.append({
            "title": str(title),
            "href": str(urls[i]) if i < len(urls) else "",
            "body": _clean(str(descriptions[i])) if i < len(descriptions) else "",
        })
    return results


_PROVIDERS: tuple[tuple[str, Callable[[str, int], list[dict]]], ...] = (
    ("duckduckgo-html", _search_ddg_html),
    ("duckduckgo-lite", _search_ddg_lite),
    ("duckduckgo-package", _search_ddgs_package),
    ("bing", _search_bing),
    ("wikipedia", _search_wikipedia),
)


def _normalize_results(results: Iterable[dict], max_results: int) -> list[dict]:
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in results:
        title = _clean(str(item.get("title", "")))
        href = str(item.get("href", "") or "").strip()
        body = _clean(str(item.get("body", "")))
        key = href or title.lower()
        if not title or not key or key in seen:
            continue
        seen.add(key)
        cleaned.append({"title": title, "href": href, "body": body})
        if len(cleaned) >= max_results:
            break
    return cleaned


def _tool_web_search(query: str, max_results: int | None = None) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "Search query is empty."}
    config_limit = _cfg_int("web_search_max_results", 5, 1, MAX_SEARCH_RESULTS)
    if max_results is None or max_results == 0:
        limit = config_limit
    else:
        try:
            limit = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
        except (TypeError, ValueError):
            limit = config_limit

    attempts: list[str] = []
    for name, provider in _ordered_providers():
        try:
            raw = provider(query, limit)
            results = _normalize_results(raw, limit)
            if results:
                return {
                    "ok": True,
                    "engine": name,
                    "query": query,
                    "results": results,
                }
            attempts.append(f"{name}: no results")
        except Exception as exc:  # noqa: BLE001
            logger.debug("web_search provider %s failed: %s", name, exc)
            attempts.append(f"{name}: {type(exc).__name__}: {exc}")

    return {
        "ok": False,
        "error": "All free search providers failed. Check the internet connection.",
        "attempts": attempts,
    }


def _tool_web_fetch(url: str, max_chars: int | None = None) -> dict:
    try:
        if not url or not url.strip().startswith(("http://", "https://")):
            return {"ok": False, "error": "URL must start with http:// or https://"}
        default_limit = _cfg_int("web_fetch_max_chars", MAX_FETCH_CHARS, 500, 30_000)
        try:
            limit = max(500, min(int(max_chars or default_limit), 30_000))
        except (TypeError, ValueError):
            limit = default_limit
        r = requests.get(url, timeout=_request_timeout(), headers=HEADERS)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        title = _clean(soup.title.get_text(" ", strip=True)) if soup.title else ""
        text = "\n".join(line for line in (t.strip() for t in soup.get_text("\n").splitlines()) if line)
        return {
            "ok": True,
            "url": r.url,
            "title": title,
            "text": text[:limit],
            "truncated": len(text) > limit,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("web_fetch failed")
        return {"ok": False, "error": str(exc)}


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="web_search",
        description=(
            "Search the web for free — no API key needed (DuckDuckGo, Bing and Wikipedia; "
            "the preferred engine is configured in Settings → Web & Search). Returns titles, "
            "URLs and snippets."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {
                    "type": "integer",
                    "description": "1-10 results (omit to use the Settings default)",
                },
            },
            "required": ["query"],
        },
        run=_tool_web_search,
    ))

    registry.register(Tool(
        name="web_fetch",
        description=(
            "Fetch a web page (free, no API key) and return its readable plain text, "
            "title and final URL."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "max_chars": {
                    "type": "integer",
                    "description": "Maximum characters to return (omit/0 to use the Settings default)",
                },
            },
            "required": ["url"],
        },
        run=_tool_web_fetch,
    ))
