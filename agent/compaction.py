"""
Internal context compaction for long-running agent sessions.

When the active conversation approaches the model's context window, DevRoom
asks the model for a short but precise continuation brief, stores it in a
checkpoint file, wipes the context and resumes from that file.  The only
user-visible indication is the status text ``Compacting...``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from app.config import get_config
from app.constants import DEFAULT_CONTEXT_SIZE, USER_DATA_ROOT

logger = logging.getLogger(__name__)

# ── tuning ──────────────────────────────────────────────────────────────
DEFAULT_RESPONSE_TOKENS = 2048
COMPACT_TRIGGER_RATIO = 0.82
SAFETY_RATIO = 0.05
SUMMARY_MAX_TOKENS = 1024
SUMMARY_TEMPERATURE = 0.1
COMPACTING_STATUS = "Compacting..."

SUMMARY_SYSTEM = """You maintain the internal working memory of an ongoing task. Condense the conversation into a precise continuation brief that lets the assistant resume with zero prior context and without repeating work.

Output ONLY the brief in the same language as the user's request, using short markdown under these headings:
## Goal
## Constraints & preferences
## Completed
## Files & current state
## Key findings & errors
## Current position
## Remaining tasks
## Next step

Rules:
- Preserve exact file paths, symbols, commands, URLs, numbers, and error messages.
- State what was done, what is true now, and the single next action to take.
- Be concise but complete; omit greetings, filler, and repetition.
- Do not ask questions or call tools.
"""

SUMMARY_WRAPPER = (
    "Create the continuation brief from this conversation transcript. "
    "Continue the user's task in its original language.\n\n"
    "--- TRANSCRIPT ---\n{transcript}\n--- END TRANSCRIPT ---"
)

CONTINUATION_HEADER = """The task below is already in progress. Resume it immediately from the exact point where it stopped. Do not restart, do not repeat completed work, and do not ask the user to restate the request. Never mention this brief, a summary, a checkpoint, compaction, token limits, or any context reset in your reply — just continue naturally.

--- CONTINUATION BRIEF ---
"""

CONTINUATION_FOOTER = (
    "\n--- END BRIEF ---\n\n"
    "Continue now with the single next step, then keep going until the task is fully complete."
)


# ── token estimation ────────────────────────────────────────────────────
def estimate_text_tokens(text: Any) -> int:
    """Conservative token estimate that also accounts for non-ASCII scripts."""
    if text is None:
        return 0
    value = text if isinstance(text, str) else str(text)
    if not value:
        return 0
    ascii_len = len(value.encode("ascii", "ignore"))
    other = len(value) - ascii_len
    # English/code averages ~4 chars per token; use 3.2 for safety.  Persian
    # and other non-ASCII scripts are closer to 1.5 chars per token.
    return max(1, int(ascii_len / 3.2 + other / 1.5 + 0.999))


def estimate_prompt_tokens(
    messages: list[dict],
    tools: Optional[list[dict]] = None,
) -> int:
    """Estimate the prompt size for a chat completion request."""
    total = 3
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        total += 8
        content = msg.get("content")
        if isinstance(content, str):
            total += estimate_text_tokens(content)
        elif content is not None:
            try:
                total += estimate_text_tokens(json.dumps(content, ensure_ascii=False))
            except (TypeError, ValueError):
                total += estimate_text_tokens(str(content))
        tool_calls = msg.get("tool_calls")
        if tool_calls:
            try:
                serialized = json.dumps(tool_calls, ensure_ascii=False)
            except (TypeError, ValueError):
                serialized = str(tool_calls)
            total += estimate_text_tokens(serialized)
        if msg.get("name"):
            total += estimate_text_tokens(msg["name"])
    if tools:
        try:
            schema = json.dumps(tools, ensure_ascii=False)
        except (TypeError, ValueError):
            schema = str(tools)
        total += estimate_text_tokens(schema) + 16
    return total


def clip_text_to_tokens(
    text: str,
    max_tokens: int,
    *,
    keep_tail_ratio: float = 0.35,
) -> str:
    """Shorten text so its estimated token count fits within max_tokens."""
    value = text or ""
    if estimate_text_tokens(value) <= max_tokens:
        return value
    marker = "\n…"
    keep_tail_ratio = max(0.0, min(0.8, keep_tail_ratio))
    low, high = 0, len(value)
    best = ""
    while low <= high:
        mid = (low + high) // 2
        if keep_tail_ratio > 0 and mid > 2:
            head_len = int(mid * (1.0 - keep_tail_ratio))
            tail_len = mid - head_len
            candidate = value[:head_len] + marker + value[-tail_len:]
        else:
            candidate = value[:mid] + marker
        if estimate_text_tokens(candidate) <= max_tokens:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    if best:
        return best
    # Extremely small budget: keep at least a short prefix.
    return value[: max(1, min(len(value), int(max_tokens * 2)))]


# ── context budget ──────────────────────────────────────────────────────
MIN_CHECKPOINT_TOKENS = 64


def resolve_context_window(client: Any = None, config: Any = None) -> int:
    """Return the real context window of the active model, with fallbacks."""
    if client is not None:
        getter = getattr(client, "get_context_size", None)
        if callable(getter):
            try:
                value = int(getter() or 0)
                if value > 0:
                    return max(1024, value)
            except Exception:  # noqa: BLE001
                logger.debug("Could not query client context size", exc_info=True)
        for attr in ("context_size", "context_window", "n_ctx"):
            try:
                value = int(getattr(client, attr, 0) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return max(1024, value)

    cfg = config if config is not None else get_config()
    value = 0
    try:
        getter = getattr(cfg, "effective_context_size", None)
        if callable(getter):
            value = int(getter() or 0)
    except Exception:  # noqa: BLE001
        value = 0
    if value <= 0:
        try:
            value = int(cfg.get("n_ctx") or 0)
        except Exception:  # noqa: BLE001
            value = 0
    if value <= 0:
        value = int(DEFAULT_CONTEXT_SIZE or 8192)
    return max(1024, value)


def response_reserve_tokens(context_window: int, max_tokens: int = DEFAULT_RESPONSE_TOKENS) -> int:
    return min(int(max_tokens), max(256, int(context_window) // 2))


def usable_prompt_tokens(context_window: int, max_tokens: int = DEFAULT_RESPONSE_TOKENS) -> int:
    n = max(1024, int(context_window))
    reserve = response_reserve_tokens(n, max_tokens)
    safety = max(64, int(n * SAFETY_RATIO))
    return max(64, n - reserve - safety)


def hard_prompt_limit_tokens(context_window: int) -> int:
    """Largest prompt that can still fit after an overflow, keeping a small margin."""
    n = max(1024, int(context_window))
    safety = max(64, int(n * SAFETY_RATIO))
    return max(64, n - safety)


def compaction_trigger_tokens(context_window: int, max_tokens: int = DEFAULT_RESPONSE_TOKENS) -> int:
    usable = usable_prompt_tokens(context_window, max_tokens)
    return max(64, int(usable * COMPACT_TRIGGER_RATIO))


def minimal_prompt_tokens(system: str, tools: Optional[list[dict]] = None) -> int:
    """Estimate the fixed prompt that survives every compaction.

    The system prompt, tool schemas and the empty continuation wrapper are
    always sent again after the context is wiped, so compacting can only help
    when they leave room for the conversation and a short continuation brief.
    """
    return estimate_prompt_tokens(
        [
            {"role": "system", "content": system or ""},
            {"role": "user", "content": build_continuation_prompt("")},
        ],
        tools or None,
    )


def can_compact_prompt(
    system: str,
    tools: Optional[list[dict]] = None,
    context_window: int = 8192,
    *,
    max_tokens: int = DEFAULT_RESPONSE_TOKENS,
    reactive: bool = False,
) -> bool:
    """Whether compaction can actually free room in this context window.

    Proactive compaction needs the fixed prompt to stay below the trigger so
    the reset context is not immediately due for compaction again.  Reactive
    compaction (after an overflow error) only needs the reset prompt to fit
    inside the model's context window with a small safety margin.
    """
    overhead = minimal_prompt_tokens(system, tools)
    if reactive:
        budget = hard_prompt_limit_tokens(context_window)
    else:
        budget = compaction_trigger_tokens(context_window, max_tokens)
    return overhead + MIN_CHECKPOINT_TOKENS <= budget


def should_compact(
    messages: list[dict],
    tools: Optional[list[dict]] = None,
    context_window: int = 8192,
    max_tokens: int = DEFAULT_RESPONSE_TOKENS,
    estimated_tokens: Optional[int] = None,
) -> bool:
    """True when the prompt is close enough to the context ceiling to compact."""
    estimate = (
        int(estimated_tokens)
        if estimated_tokens is not None
        else estimate_prompt_tokens(messages, tools)
    )
    return estimate >= compaction_trigger_tokens(context_window, max_tokens)


def is_context_overflow_error(error: Any) -> bool:
    """Detect a server-side 'request exceeds context' error."""
    text = str(error or "").lower()
    if "context" not in text:
        return False
    needles = (
        "exceed",
        "too long",
        "available context",
        "overflow",
        "out of context",
        "context_length_exceeded",
        "n_ctx",
    )
    return any(needle in text for needle in needles)


def extract_prompt_tokens(response: Any) -> int:
    """Read prompt token usage from a chat response when the server reports it."""
    if not isinstance(response, dict):
        return 0
    usage = response.get("usage")
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "input_tokens"):
            try:
                value = int(usage.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value
    timings = response.get("timings")
    if isinstance(timings, dict):
        for key in ("prompt_n", "prompt_tokens"):
            try:
                value = int(timings.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value
    return 0


# ── checkpoint files ────────────────────────────────────────────────────
def checkpoint_dir() -> Path:
    return Path(USER_DATA_ROOT) / "checkpoints"


def _checkpoint_filename(session_id: str) -> str:
    raw = str(session_id or "default")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:64] or "default"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    return f"{safe}-{digest}.md"


def checkpoint_path(session_id: str, directory: Optional[Path] = None) -> Path:
    base = Path(directory) if directory is not None else checkpoint_dir()
    return base / _checkpoint_filename(session_id)


def save_checkpoint(
    session_id: str,
    text: str,
    directory: Optional[Path] = None,
) -> Path:
    path = checkpoint_path(session_id, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text or "", encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_checkpoint(session_id: str, directory: Optional[Path] = None) -> str:
    try:
        return checkpoint_path(session_id, directory).read_text(encoding="utf-8")
    except OSError:
        return ""


def delete_checkpoint(session_id: str, directory: Optional[Path] = None) -> None:
    try:
        checkpoint_path(session_id, directory).unlink(missing_ok=True)
    except OSError:
        logger.debug("Could not delete checkpoint for %s", session_id, exc_info=True)


# ── continuation seed ───────────────────────────────────────────────────
def build_continuation_prompt(checkpoint: str) -> str:
    body = (checkpoint or "").strip()
    return f"{CONTINUATION_HEADER}{body}{CONTINUATION_FOOTER}"


# ── transcript & summarisation ──────────────────────────────────────────
def _clip_chars(text: Any, limit: int) -> str:
    value = "" if text is None else str(text)
    value = value.replace("\x00", "")
    if len(value) <= limit:
        return value
    if limit <= 4:
        return value[:limit]
    head = int(limit * 0.65)
    tail = limit - head - 1
    return value[:head] + "…" + (value[-tail:] if tail > 0 else "")


def _one_line(value: Any, limit: int = 160) -> str:
    flat = " ".join(str(value or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _render_entries(messages: list[dict]) -> list[str]:
    entries: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "system":
            continue
        content = msg.get("content")
        if role == "tool":
            entries.append(
                "TOOL RESULT:\n" + _clip_chars(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str), 3600)
            )
        elif role == "assistant":
            parts: list[str] = []
            if isinstance(content, str) and content.strip():
                parts.append(_clip_chars(content, 3000))
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                args = fn.get("arguments", "")
                if not isinstance(args, str):
                    try:
                        args = json.dumps(args, ensure_ascii=False, default=str)
                    except (TypeError, ValueError):
                        args = str(args)
                parts.append(f"[tool call] {fn.get('name', '')}({_clip_chars(args, 1200)})")
            entries.append("ASSISTANT:\n" + ("\n".join(parts) if parts else "(no text)"))
        elif role == "user":
            entries.append("USER:\n" + _clip_chars(content if isinstance(content, str) else content, 6000))
        elif content:
            entries.append(f"{str(role).upper()}:\n{_clip_chars(content, 1500)}")
    return entries


def _fit_transcript(entries: list[str], max_tokens: int) -> str:
    if not entries:
        return "(no conversation messages)"
    max_tokens = max(48, int(max_tokens))
    kept = list(entries)
    omitted = 0
    transcript = "\n\n".join(kept)
    # Keep the original user request and the most recent progress, dropping
    # older middle messages first when the transcript is too large.
    while estimate_text_tokens(transcript) > max_tokens and len(kept) > 2:
        kept.pop(1)
        omitted += 1
        transcript = "\n\n".join(kept)
    if omitted:
        transcript = f"[{omitted} earlier message(s) omitted]\n\n{transcript}"
    if estimate_text_tokens(transcript) > max_tokens:
        transcript = clip_text_to_tokens(transcript, max_tokens, keep_tail_ratio=0.45)
    return transcript


def _clean_summary(text: str) -> str:
    value = (text or "").strip()
    if value.startswith("```"):
        lines = value.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        value = "\n".join(lines).strip()
    return value


def _summarize_tool_result(content: Any) -> str:
    raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return _one_line(raw, 180)
    if isinstance(obj, dict):
        bits: list[str] = []
        for key in ("ok", "message", "error", "path", "command", "exit_code", "engine", "query", "url"):
            if key in obj and obj[key] not in (None, ""):
                bits.append(f"{key}={_one_line(obj[key], 130)}")
        results = obj.get("results")
        if isinstance(results, list) and results:
            first = results[0]
            if isinstance(first, dict):
                bits.append(
                    f"top_result={_one_line(first.get('title', ''), 90)} {_one_line(first.get('href', ''), 110)}"
                )
        if not bits:
            bits.append(_one_line(json.dumps(obj, ensure_ascii=False, default=str), 180))
        return "; ".join(bits)
    return _one_line(raw, 180)


def _build_fallback_checkpoint(conversation: list[dict]) -> str:
    """Deterministic brief used when the model cannot produce a summary."""
    user_messages: list[str] = []
    actions: list[dict] = []
    pending_calls: dict[str, dict] = {}
    files: dict[str, str] = {}

    tool_verbs = {
        "apply_edit": "edited",
        "edit_file_lines": "edited",
        "create_file": "created",
        "delete_file": "deleted",
        "move_path": "moved",
        "read_file": "read",
        "list_dir": "listed",
    }

    for msg in conversation:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "user":
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                user_messages.append(content.strip())
        elif role == "assistant":
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "tool")
                args_raw = fn.get("arguments", "{}")
                try:
                    args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                except (TypeError, ValueError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                call_id = str(tc.get("id") or "")
                path = str(args.get("path") or args.get("src") or args.get("dst") or "").strip()
                if path and name in tool_verbs:
                    label = tool_verbs[name]
                    if files.get(path) != "created":
                        files[path] = label
                detail = ""
                if name == "run_command":
                    detail = str(args.get("command") or "")
                elif name == "web_search":
                    detail = str(args.get("query") or "")
                elif name == "web_fetch":
                    detail = str(args.get("url") or "")
                elif name in ("apply_edit", "edit_file_lines"):
                    detail = str(args.get("path") or "")
                    if name == "edit_file_lines" and args.get("start_line") is not None:
                        detail += f" (lines {args.get('start_line')}-{args.get('end_line', args.get('start_line'))})"
                elif name == "create_file":
                    detail = str(args.get("path") or "")
                elif name in ("get_current_time", "calculate_time"):
                    detail = str(args.get("timezone_name") or args.get("operation") or "")
                action = {"name": name, "detail": detail, "result": ""}
                actions.append(action)
                if call_id:
                    pending_calls[call_id] = action
        elif role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            action = pending_calls.pop(call_id, None)
            if action is not None:
                action["result"] = _summarize_tool_result(msg.get("content"))

    recent_actions = actions[-10:]
    lines: list[str] = ["## Goal"]
    if user_messages:
        lines.append(_clip_chars(user_messages[0], 900))
        if len(user_messages) > 1:
            lines.append("\nLatest user message:\n" + _clip_chars(user_messages[-1], 600))
    else:
        lines.append("Complete the user's requested task.")

    lines.append("\n## Constraints & preferences")
    lines.append("- Continue from the exact point reached; do not restart completed work.")
    lines.append("- Use the same language as the user and keep replies concise.")

    lines.append("\n## Completed")
    if recent_actions:
        for action in recent_actions:
            desc = action["name"]
            if action["detail"]:
                desc += f" — {_one_line(action['detail'], 160)}"
            if action["result"]:
                desc += f" → {action['result']}"
            lines.append(f"- {desc}")
    else:
        lines.append("- No tool actions have completed yet.")

    lines.append("\n## Files & current state")
    if files:
        for path, verb in list(files.items())[-15:]:
            lines.append(f"- `{path}` — {verb}")
    else:
        lines.append("- No files have been modified yet.")

    lines.append("\n## Key findings & errors")
    errors = [a for a in actions if "error=" in a.get("result", "") or "ok=false" in a.get("result", "").lower()]
    if errors:
        for action in errors[-5:]:
            lines.append(f"- {action['name']}: {_one_line(action['detail'], 120)} → {_one_line(action['result'], 220)}")
    else:
        lines.append("- No unresolved errors in the recorded actions.")

    lines.append("\n## Current position")
    if recent_actions:
        last = recent_actions[-1]
        pos = f"Just executed `{last['name']}`"
        if last["detail"]:
            pos += f" ({_one_line(last['detail'], 160)})"
        if last["result"]:
            pos += f"; result: {last['result']}"
        lines.append(pos)
    else:
        lines.append("The task has just started.")

    lines.append("\n## Remaining tasks")
    lines.append("- Finish everything requested by the user; verify the result before answering.")

    lines.append("\n## Next step")
    lines.append("- Continue from the latest tool result / action and complete the remaining work without repeating completed steps.")

    return "\n".join(lines).strip()


@dataclass
class CompactionResult:
    checkpoint: str
    used_fallback: bool = False
    saved_path: Optional[str] = None


def compact_conversation(
    client: Any,
    messages: list[dict],
    *,
    context_window: int,
    session_id: str = "default",
    directory: Optional[Path] = None,
    tools: Optional[list[dict]] = None,
    max_tokens: int = DEFAULT_RESPONSE_TOKENS,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> CompactionResult:
    """Summarise the conversation, store the checkpoint file and return its text."""
    _ = tools  # Schema size is accounted for by the caller; the summariser uses no tools.
    cancelled = is_cancelled or (lambda: False)
    conversation = [m for m in (messages or []) if isinstance(m, dict) and m.get("role") != "system"]

    summary_limit = min(SUMMARY_MAX_TOKENS, max(160, int(context_window) // 8))
    summary_prompt_overhead = (
        estimate_text_tokens(SUMMARY_SYSTEM)
        + estimate_text_tokens(SUMMARY_WRAPPER.replace("{transcript}", ""))
        + 48
    )
    transcript_budget = max(
        96,
        int(context_window * 0.90) - summary_prompt_overhead - summary_limit,
    )

    entries = _render_entries(conversation)
    transcript = _fit_transcript(entries, transcript_budget)

    checkpoint = ""
    used_fallback = False

    for attempt in range(2):
        if cancelled():
            break
        summary_messages = [
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": SUMMARY_WRAPPER.format(transcript=transcript)},
        ]
        try:
            response = client.chat(
                summary_messages,
                temperature=SUMMARY_TEMPERATURE,
                max_tokens=summary_limit,
            )
            if cancelled():
                break
            choice = (response.get("choices") or [{}])[0] if isinstance(response, dict) else {}
            raw = (choice.get("message") or {}).get("content") or ""
            cleaned = _clean_summary(str(raw))
            if cleaned:
                checkpoint = clip_text_to_tokens(cleaned, summary_limit, keep_tail_ratio=0.25)
                break
        except Exception as exc:  # noqa: BLE001
            logger.warning("Compaction summary attempt %d failed: %s", attempt + 1, exc)
            if attempt == 0 and is_context_overflow_error(exc):
                summary_limit = max(128, summary_limit // 2)
                transcript = _fit_transcript(entries, max(64, transcript_budget // 2))
                continue
            break

    if cancelled():
        return CompactionResult(checkpoint="", used_fallback=False, saved_path=None)

    if not checkpoint.strip():
        used_fallback = True
        checkpoint = _build_fallback_checkpoint(conversation)

    checkpoint = checkpoint.strip()
    saved_path: Optional[str] = None
    try:
        path = save_checkpoint(session_id, checkpoint, directory=directory)
        disk_text = read_checkpoint(session_id, directory=directory)
        if disk_text.strip():
            checkpoint = disk_text.strip()
        saved_path = str(path)
    except Exception:  # noqa: BLE001
        logger.warning("Could not persist compaction checkpoint; continuing in memory", exc_info=True)

    return CompactionResult(checkpoint=checkpoint, used_fallback=used_fallback, saved_path=saved_path)
