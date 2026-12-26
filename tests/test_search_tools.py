"""Tests for the free (no API key) web search tool and its HTML parsers."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.tools import search_tools  # noqa: E402


DDG_HTML = """
<html><body>
<div class="result results_links">
  <h2 class="result__title">
    <a rel="nofollow" class="result__a"
       href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs&amp;rut=abc">Example Docs</a>
  </h2>
  <a class="result__snippet" href="#">Learn about <b>example</b> things here.</a>
</div>
<div class="result results_links">
  <h2 class="result__title">
    <a rel="nofollow" class="result__a" href="https://python.org/">Python</a>
  </h2>
  <a class="result__snippet" href="#">Official Python website.</a>
</div>
</body></html>
"""

DDG_LITE = """
<html><body><table>
<tr><td><a rel="nofollow" href="https://example.org/a" class="result-link">Result A</a></td></tr>
<tr><td class="result-snippet">Snippet for A</td></tr>
<tr><td><a rel="nofollow" href="https://example.org/b" class="result-link">Result B</a></td></tr>
<tr><td class="result-snippet">Snippet for B</td></tr>
</table></body></html>
"""

BING_HTML = """
<html><body><ol>
<li class="b_algo"><h2><a href="https://bing-result.example/page">Bing Result</a></h2>
  <div class="b_caption"><p>Bing snippet text</p></div></li>
</ol></body></html>
"""


def test_parse_ddg_html_unwraps_redirect_links():
    results = search_tools._parse_ddg_html(DDG_HTML, max_results=5)
    assert len(results) == 2
    assert results[0]["title"] == "Example Docs"
    assert results[0]["href"] == "https://example.com/docs"
    assert results[0]["body"] == "Learn about example things here."
    assert results[1]["href"] == "https://python.org/"


def test_parse_ddg_lite():
    results = search_tools._parse_ddg_lite(DDG_LITE, max_results=5)
    assert [r["title"] for r in results] == ["Result A", "Result B"]
    assert results[0]["body"] == "Snippet for A"
    assert results[1]["href"] == "https://example.org/b"


def test_parse_bing():
    results = search_tools._parse_bing_html(BING_HTML, max_results=5)
    assert len(results) == 1
    assert results[0] == {
        "title": "Bing Result",
        "href": "https://bing-result.example/page",
        "body": "Bing snippet text",
    }


def test_web_search_falls_back_to_next_free_provider(monkeypatch):
    calls = []

    def broken(_query, _limit):
        calls.append("broken")
        raise RuntimeError("blocked")

    def working(_query, _limit):
        calls.append("working")
        return [{"title": "Free Hit", "href": "https://free.example", "body": "ok"}]

    monkeypatch.setattr(search_tools, "_PROVIDERS", (("broken", broken), ("working", working)))
    res = search_tools._tool_web_search("python", max_results=3)

    assert res["ok"] is True
    assert res["engine"] == "working"
    assert res["results"] == [{"title": "Free Hit", "href": "https://free.example", "body": "ok"}]
    assert calls == ["broken", "working"]


def test_web_search_all_providers_fail(monkeypatch):
    def broken(_query, _limit):
        raise RuntimeError("offline")

    monkeypatch.setattr(search_tools, "_PROVIDERS", (("broken", broken),))
    res = search_tools._tool_web_search("python")
    assert res["ok"] is False
    assert res["attempts"]


def test_web_search_dedupes_and_limits(monkeypatch):
    def provider(_query, _limit):
        return [
            {"title": "A", "href": "https://a.example", "body": "1"},
            {"title": "A duplicate", "href": "https://a.example", "body": "2"},
            {"title": "B", "href": "https://b.example", "body": "3"},
        ]

    monkeypatch.setattr(search_tools, "_PROVIDERS", (("fake", provider),))
    res = search_tools._tool_web_search("q", max_results=2)
    assert [r["title"] for r in res["results"]] == ["A", "B"]


def test_web_fetch_rejects_non_http():
    res = search_tools._tool_web_fetch("file:///etc/passwd")
    assert res["ok"] is False
