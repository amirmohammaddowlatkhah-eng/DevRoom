"""Pure formatting helpers for the Agent workspace.

Kept free of Qt so transcript parsing, HTML escaping, and timestamp rules can
be unit-tested quickly. Rendering widgets live in ``ui.agent.widgets``.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

# ── Markdown splitting ───────────────────────────────────────────────────
_FENCE_RE = re.compile(r"^\s*```\s*([A-Za-z0-9_.+#-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_UL_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
_OL_RE = re.compile(r"^\s*\d+[.)]\s+(.+)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])")
_TOKEN_RE = re.compile(r"\x00(\d+)\x00")

_INLINE_CODE_STYLE = (
    "background-color:#202a45; color:#c9d9ff; "
    "font-family:'Cascadia Code','Consolas',monospace; font-size:12px;"
)


@dataclass(frozen=True, slots=True)
class MarkdownBlock:
    """A parsed transcript block: prose rendered by QLabel or a code block."""

    kind: Literal["markdown", "code"]
    content: str
    language: str = ""


def parse_markdown(text: str) -> list[MarkdownBlock]:
    """Split model output into markdown prose and fenced code blocks.

    Unterminated fences (common while a response is still streaming) are
    treated as a code block so partial output never leaks raw backticks.
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    blocks: list[MarkdownBlock] = []
    buffer: list[str] = []
    code_lines: list[str] = []
    in_code = False
    language = ""

    def flush_text() -> None:
        nonlocal buffer
        content = "\n".join(buffer).strip("\n")
        if content.strip():
            blocks.append(MarkdownBlock("markdown", content))
        buffer = []

    for line in lines:
        fence = _FENCE_RE.match(line)
        if fence:
            if not in_code:
                flush_text()
                in_code = True
                language = (fence.group(1) or "").strip().lower()
                code_lines = []
            else:
                code = "\n".join(code_lines).rstrip("\n")
                if code:
                    blocks.append(MarkdownBlock("code", code, language))
                in_code = False
                language = ""
                code_lines = []
            continue
        if in_code:
            code_lines.append(line)
        else:
            buffer.append(line)

    if in_code:
        code = "\n".join(code_lines).rstrip("\n")
        if code:
            blocks.append(MarkdownBlock("code", code, language))
    else:
        flush_text()
    return blocks


# ── Inline markdown -> safe rich text ────────────────────────────────────
def _emphasis(escaped: str) -> str:
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    escaped = _ITALIC_RE.sub(r"<i>\1</i>", escaped)
    return escaped


def inline_markdown_to_html(text: str) -> str:
    """Convert inline markdown to Qt-compatible HTML, escaping all raw HTML."""
    tokens: list[str] = []

    def protect_code(match: re.Match[str]) -> str:
        tokens.append(
            f'<code style="{_INLINE_CODE_STYLE}">{html.escape(match.group(1), quote=True)}</code>'
        )
        return f"\x00{len(tokens) - 1}\x00"

    working = _INLINE_CODE_RE.sub(protect_code, text)
    working = html.escape(working, quote=True)

    def render_link(match: re.Match[str]) -> str:
        label = _emphasis(match.group(1))
        url = match.group(2).replace("&amp;", "&")
        safe_url = html.escape(url, quote=True)
        return f'<a href="{safe_url}" style="color:#8ab4f8; text-decoration:none;">{label}</a>'

    working = _LINK_RE.sub(render_link, working)
    working = _emphasis(working)
    return _TOKEN_RE.sub(lambda m: tokens[int(m.group(1))], working)


def markdown_to_html(text: str) -> str:
    """Render one prose block (paragraphs, headings, lists, quotes)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    parts: list[str] = []
    i = 0
    total = len(lines)

    while i < total:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue

        heading = _HEADING_RE.match(stripped)
        if heading:
            level = len(heading.group(1))
            size = {1: 19, 2: 17, 3: 15, 4: 13}.get(level, 13)
            parts.append(
                f'<p style="margin-top:2px; margin-bottom:7px;">'
                f'<span style="font-size:{size}px; font-weight:700; color:#f1f5ff;">'
                f"{inline_markdown_to_html(heading.group(2))}</span></p>"
            )
            i += 1
            continue

        if _UL_RE.match(raw):
            parts.append(_render_list(lines, i, ordered=False))
            i = _consume_list(lines, i, ordered=False)
            continue

        if _OL_RE.match(raw):
            parts.append(_render_list(lines, i, ordered=True))
            i = _consume_list(lines, i, ordered=True)
            continue

        if _QUOTE_RE.match(raw):
            quote_lines: list[str] = []
            while i < total:
                quote = _QUOTE_RE.match(lines[i])
                if not quote:
                    break
                quote_lines.append(inline_markdown_to_html(quote.group(1)))
                i += 1
            body = "<br>".join(quote_lines)
            parts.append(
                f'<blockquote style="margin-left:10px; margin-top:3px; margin-bottom:8px;">'
                f'<span style="color:#a9b7de;">{body}</span></blockquote>'
            )
            continue

        paragraph: list[str] = []
        while i < total:
            line = lines[i]
            if not line.strip():
                break
            if (
                _HEADING_RE.match(line)
                or _UL_RE.match(line)
                or _OL_RE.match(line)
                or _QUOTE_RE.match(line)
            ):
                break
            paragraph.append(inline_markdown_to_html(line.strip()))
            i += 1
        parts.append(
            '<p style="margin-top:0px; margin-bottom:8px;">'
            + "<br>".join(paragraph)
            + "</p>"
        )

    return "".join(parts)


def _consume_list(lines: list[str], start: int, *, ordered: bool) -> int:
    pattern = _OL_RE if ordered else _UL_RE
    index = start
    while index < len(lines) and pattern.match(lines[index]):
        index += 1
    return index


def _render_list(lines: list[str], start: int, *, ordered: bool) -> str:
    pattern = _OL_RE if ordered else _UL_RE
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    index = start
    while index < len(lines):
        match = pattern.match(lines[index])
        if not match:
            break
        items.append(
            f'<li style="margin-bottom:3px;">{inline_markdown_to_html(match.group(1))}</li>'
        )
        index += 1
    return (
        f'<{tag} style="margin-top:2px; margin-bottom:8px; -qt-list-indent:1;">'
        + "".join(items)
        + f"</{tag}>"
    )


# ── Time helpers ─────────────────────────────────────────────────────────
def _local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def friendly_time(dt: datetime, *, now: datetime | None = None) -> str:
    """Compact timestamp for conversation lists: 14:05 / Yesterday / Dec 12."""
    reference = _local(now or datetime.now(timezone.utc))
    local = _local(dt)
    if local.date() == reference.date():
        return local.strftime("%H:%M")
    if local.date() == reference.date() - timedelta(days=1):
        return "Yesterday"
    if local.year == reference.year:
        return f"{local.strftime('%b')} {local.day}"
    return f"{local.strftime('%b')} {local.day}, {local.year}"


def friendly_datetime(dt: datetime) -> str:
    local = _local(dt)
    return f"{local.strftime('%b')} {local.day}, {local.year} · {local.strftime('%H:%M')}"


def clock_time(dt: datetime) -> str:
    return _local(dt).strftime("%H:%M")


def format_duration(duration_ms: int | None) -> str:
    if duration_ms is None:
        return "Running"
    if duration_ms < 1000:
        return f"{max(1, duration_ms)} ms"
    seconds = duration_ms / 1000.0
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rem = divmod(int(round(seconds)), 60)
    return f"{minutes}m {rem:02d}s"
