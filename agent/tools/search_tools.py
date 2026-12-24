"""
Web search and fetch tools using DuckDuckGo (no API key required).
"""
from __future__ import annotations

import logging

import requests
from bs4 import BeautifulSoup

from agent.tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

MAX_FETCH_CHARS = 5000


def _tool_web_search(query: str, max_results: int = 5) -> dict:
    try:
        from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        cleaned = [
            {"title": r.get("title", ""), "href": r.get("href", ""), "body": r.get("body", "")}
            for r in results
        ]
        return {"ok": True, "results": cleaned}
    except Exception as exc:  # noqa: BLE001
        logger.exception("web_search failed")
        return {"ok": False, "error": str(exc)}


def _tool_web_fetch(url: str) -> dict:
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "DevRoom/0.1"})
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text(separator="\n", strip=True)
        return {"ok": True, "text": text[:MAX_FETCH_CHARS]}
    except Exception as exc:  # noqa: BLE001
        logger.exception("web_fetch failed")
        return {"ok": False, "error": str(exc)}


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="web_search",
        description="Search the web via DuckDuckGo and return top results.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
        run=_tool_web_search,
    ))

    registry.register(Tool(
        name="web_fetch",
        description="Fetch the text content of a URL (plain text, no HTML).",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
        run=_tool_web_fetch,
    ))