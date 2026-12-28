"""
Agentic loop.
1. Sends messages + conversation history + IDE context to the model
2. Executes tool calls immediately (NO confirmation prompts) inside the active
   project root only — every tool refuses to run when no project path exists
3. Feeds results back to the model until a final answer is produced
4. Reports live whether the CMD tool is currently in use
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from typing import Callable, Optional, Union

from agent import compaction
from agent.context import get_context
from agent.memory import recall, remember
from agent.prompt_builder import build_system_prompt
from agent.tools.registry import get_tool_registry
from agent.tools.scope import (
    get_project_root,
    get_project_root_info,
    no_project_error,
    project_root_scope,
)
from ai import token_usage
from ai.client import AIClientError, LlamaClient
from app.config import get_config
from app.constants import AIEditorMode, ToolMode

logger = logging.getLogger(__name__)

TRUNCATION_MARKER = "[TRUNCATED_BY_TOKENS]"

ConfirmCallback = Callable[[str, dict], bool]
ShellApprovalCallback = Callable[[dict], str]
StatusCallback = Callable[[str], None]
CmdStatusCallback = Callable[[bool, str], None]
ToolEventCallback = Callable[[dict], None]
ContextResetCallback = Callable[[dict], None]
UsageCallback = Callable[[dict], None]

# Names the model might use for the CMD tool; all map to `run_command`.
CMD_TOOL_ALIASES = {
    "run_command", "cmd", "cmd_run", "run_cmd", "shell", "terminal",
    "execute_command", "exec", "powershell", "bash",
}

_CMD_STATUS_LINE_RE = re.compile(r"(?im)^[ \t]*(?:🖥️\s*)?CMD\s*tool\s*:.*(?:\r?\n)?")

# Tools that reach the internet; hidden and refused when "Allow AI to search the web" is off.
_WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})


def _canonical_tool_name(name: str) -> str:
    return "run_command" if name in CMD_TOOL_ALIASES else name


def _one_line(text: str, limit: int = 120) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class AgentLoop:
    """Runs a user turn through the agentic loop."""

    def __init__(
        self,
        client: LlamaClient,
        confirm: Optional[ConfirmCallback] = None,
        shell_approval: Optional[ShellApprovalCallback] = None,
        on_status: Optional[StatusCallback] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        on_cmd_status: Optional[CmdStatusCallback] = None,
        on_tool_event: Optional[ToolEventCallback] = None,
        on_context_reset: Optional[ContextResetCallback] = None,
        on_usage: Optional[UsageCallback] = None,
        session_id: str = "default",
        checkpoint_dir=None,
    ) -> None:
        self._client = client
        # Legacy confirmation hook kept for callers; shell commands use the
        # dedicated three-way approval callback (Allow once / always / Deny).
        self._confirm = confirm
        self._shell_approval = shell_approval
        self._on_status = on_status or (lambda msg: None)
        self._is_cancelled = is_cancelled or (lambda: False)
        self._on_cmd_status = on_cmd_status or (lambda active, cmd: None)
        self._on_tool_event = on_tool_event or (lambda event: None)
        self._on_context_reset = on_context_reset or (lambda info: None)
        self._on_usage = on_usage or (lambda info: None)
        self._session_id = session_id or "default"
        self._checkpoint_dir = checkpoint_dir
        self._config = get_config()
        self.last_checkpoint = ""
        self.last_usage: dict = {}

    def _cfg_bool(self, key: str, default: bool = False) -> bool:
        try:
            getter = getattr(self._config, "get_bool", None)
            if callable(getter):
                return bool(getter(key, default))
            val = self._config.get(key, default)
            if isinstance(val, str):
                return val.lower() == "true"
            return bool(val)
        except Exception:  # noqa: BLE001
            return default

    def _set_cmd_status(self, active: bool, command: str = "") -> None:
        try:
            self._on_cmd_status(active, command)
        except Exception:  # noqa: BLE001
            logger.debug("cmd status callback failed", exc_info=True)

    def _emit_tool_event(self, event: dict) -> None:
        try:
            self._on_tool_event(event)
        except Exception:  # noqa: BLE001
            logger.debug("tool event callback failed", exc_info=True)

    def _set_status(self, text: str) -> None:
        try:
            self._on_status(text)
        except Exception:  # noqa: BLE001
            logger.debug("status callback failed", exc_info=True)

    def _emit_context_reset(self, info: dict) -> None:
        try:
            self._on_context_reset(info)
        except Exception:  # noqa: BLE001
            logger.debug("context reset callback failed", exc_info=True)

    def _emit_usage(self, info: dict) -> None:
        self.last_usage = dict(info)
        try:
            self._on_usage(self.last_usage)
        except Exception:  # noqa: BLE001
            logger.debug("usage callback failed", exc_info=True)

    def _build_reset_messages(
        self,
        system: str,
        checkpoint_text: str,
        tools: Optional[list[dict]],
        context_window: int,
    ) -> tuple[list[dict], str]:
        """Build the fresh post-compaction prompt from the checkpoint text."""
        seed = compaction.build_continuation_prompt(checkpoint_text)
        base = compaction.minimal_prompt_tokens(system, tools)
        trigger = compaction.compaction_trigger_tokens(context_window)
        # Prefer keeping the reset context below the proactive trigger so it is
        # not immediately due again; when only reactive compaction can fit the
        # prompt, clip the brief to the usable prompt budget instead.
        if base + compaction.MIN_CHECKPOINT_TOKENS <= trigger:
            target = trigger
        else:
            target = compaction.hard_prompt_limit_tokens(context_window)
        available = target - base
        if available > 0 and compaction.estimate_text_tokens(checkpoint_text) > available:
            checkpoint_text = compaction.clip_text_to_tokens(
                checkpoint_text, max(48, available), keep_tail_ratio=0.25
            )
            try:
                compaction.save_checkpoint(
                    self._session_id, checkpoint_text, directory=self._checkpoint_dir
                )
            except Exception:  # noqa: BLE001
                logger.debug("Could not update compacted checkpoint file", exc_info=True)
            seed = compaction.build_continuation_prompt(checkpoint_text)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": seed},
        ], checkpoint_text

    def _finalize_response(self, text: str, cmd_used: bool, commands: list[str]) -> str:
        """Attach the canonical live CMD-tool usage line to every answer."""
        cleaned = _CMD_STATUS_LINE_RE.sub("", text or "")
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        if cmd_used:
            n = len(commands)
            noun = "command" if n == 1 else "commands"
            footer = f"🖥️ CMD tool: in use — {n} {noun} executed in this turn."
        else:
            footer = "🖥️ CMD tool: not in use."
        return f"{cleaned}\n\n{footer}" if cleaned else footer

    def run(
        self,
        user_message: str,
        history: Optional[list[dict]] = None,
        checkpoint: str = "",
    ) -> str:
        """Run one turn inside an undo checkpoint journal (when a project is open)."""
        root = None
        try:
            info = get_project_root_info()
            if isinstance(info, dict):
                root = info.get("root")
        except Exception:  # noqa: BLE001
            root = None
        journaling = False
        if root:
            try:
                from agent import checkpoints

                checkpoints.begin_turn(root, user_message)
                journaling = True
            except Exception:  # noqa: BLE001
                logger.debug("Could not start agent checkpoint", exc_info=True)
        try:
            return self._run_inner(user_message, history, checkpoint)
        finally:
            if journaling:
                try:
                    from agent import checkpoints

                    checkpoints.end_turn()
                except Exception:  # noqa: BLE001
                    logger.debug("Could not close agent checkpoint", exc_info=True)

    def _run_inner(
        self,
        user_message: str,
        history: Optional[list[dict]] = None,
        checkpoint: str = "",
    ) -> str:
        """
        Process one user message with optional prior chat history and an optional
        saved continuation brief from an earlier compaction.
        Returns the model's final text response.
        """
        mode = self._config.get("ai_editor_mode", AIEditorMode.CHAT.value)
        system = build_system_prompt(mode)
        ctx = get_context().to_prompt()
        if ctx:
            system += "\n\nCurrent IDE Context:\n" + ctx
        try:
            scope_info = get_project_root_info()
        except Exception:  # noqa: BLE001
            scope_info = {}
        if scope_info.get("root"):
            system += (
                "\n\nActive project root: "
                f"{scope_info['root']} (source: {scope_info.get('source') or 'project'}). "
                "All tools are restricted to this root; relative paths resolve inside it."
            )
            try:
                from agent.project_memory import format_project_memory
                from agent.rag import build_rag_context

                memory_text = format_project_memory(scope_info.get("root"))
                if memory_text:
                    system += (
                        "\n\nLong-term project memory (decisions/patterns from earlier sessions; "
                        "save new durable facts with remember_project):\n" + memory_text
                    )
                if self._cfg_bool("rag_enabled", True):
                    snippets = build_rag_context(
                        scope_info.get("root"), user_message, top_k=4
                    )
                    if snippets:
                        system += (
                            "\n\nRelevant project snippets from the local index "
                            "(use search_knowledge to explore further):\n" + snippets
                        )
            except Exception:  # noqa: BLE001
                logger.debug("Could not inject project context", exc_info=True)
        else:
            system += (
                "\n\n⚠️ NO PROJECT PATH IS AVAILABLE. Every tool call will return a "
                "no-project error until the user opens a main project, selects a "
                "project with a workspace folder in Project Management, or opens a "
                "folder in the Local files tree. Tell the user this instead of "
                "trying to access files outside a project."
            )
        now_local = datetime.now().astimezone()
        system += (
            "\n\nCurrent local date & time: "
            f"{now_local.strftime('%A, %Y-%m-%d %H:%M:%S %Z')} "
            f"(UTC offset {now_local.strftime('%z')}). "
            "Use get_current_time / calculate_time for other timezones or date math."
        )

        # Always expose every tool (CMD, files, web, code, memory) — no restrictions.
        tools = self._get_tools_for_mode(self._config.get("tool_mode", ToolMode.AUTO.value))
        context_window = compaction.resolve_context_window(self._client, self._config)
        # Compaction cannot shrink the system prompt or tool schemas. When
        # they already fill the context (tiny-context models), compacting on
        # every message would loop forever, so skip it unless it can help.
        can_compact_proactively = compaction.can_compact_prompt(
            system, tools or None, context_window
        )
        can_compact_reactively = compaction.can_compact_prompt(
            system, tools or None, context_window, reactive=True
        )

        messages: list[dict] = [{"role": "system", "content": system}]
        history_items = [m for m in (history or []) if isinstance(m, dict)]
        seed_checkpoint = (checkpoint or "").strip()
        if seed_checkpoint:
            seed = compaction.build_continuation_prompt(seed_checkpoint)
            # A post-compaction history may start with the assistant reply that
            # followed the checkpoint; fold it into the seed so the chat
            # normaliser does not discard a leading assistant message.
            leading: list[str] = []
            while history_items and history_items[0].get("role") == "assistant":
                item = history_items.pop(0)
                text = str(item.get("content") or "").strip()
                if text:
                    leading.append(text)
            if leading:
                seed += (
                    "\n\nAssistant's most recent reply (for continuity only):\n"
                    + "\n\n".join(leading[-2:])
                )
            messages.append({"role": "user", "content": seed})
            self.last_checkpoint = seed_checkpoint
        for m in history_items[-12:]:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"], "content": m["content"]})

        if not messages or messages[-1].get("content") != user_message:
            messages.append({"role": "user", "content": user_message})

        final_text = ""
        cmd_used = False
        cmd_commands: list[str] = []
        step = 0
        calibration = 1.0
        just_compacted = False
        force_compact = False
        self.last_usage = {}
        cumulative_prompt = 0
        cumulative_completion = 0
        cumulative_total = 0

        # Run until the model produces a final answer, the user cancels, or the
        # model call fails. There is intentionally no fixed step limit.
        while True:
            if self._is_cancelled():
                return "⏹️ Cancelled by user."

            estimated_raw = compaction.estimate_prompt_tokens(messages, tools or None)
            estimated = int(estimated_raw * calibration)
            trigger = compaction.compaction_trigger_tokens(context_window)

            # Context compaction: compact shortly before the token ceiling, then
            # replace the active context with the saved continuation brief.
            if force_compact or (
                can_compact_proactively
                and not just_compacted
                and estimated >= trigger
                and len(messages) > 1
            ):
                self._set_status(compaction.COMPACTING_STATUS)
                try:
                    result = compaction.compact_conversation(
                        self._client,
                        messages,
                        context_window=context_window,
                        session_id=self._session_id,
                        directory=self._checkpoint_dir,
                        tools=tools or None,
                        is_cancelled=self._is_cancelled,
                    )
                    new_checkpoint = (result.checkpoint or "").strip()
                except Exception:  # noqa: BLE001
                    logger.warning("Compaction failed; using deterministic brief", exc_info=True)
                    new_checkpoint = compaction._build_fallback_checkpoint(messages[1:])
                if self._is_cancelled():
                    return "⏹️ Cancelled by user."
                if not new_checkpoint:
                    new_checkpoint = compaction._build_fallback_checkpoint(messages[1:])

                cleared = max(0, len(messages) - 1)
                messages, new_checkpoint = self._build_reset_messages(
                    system, new_checkpoint, tools or None, context_window
                )
                self.last_checkpoint = new_checkpoint
                self._emit_context_reset({
                    "checkpoint": new_checkpoint,
                    "session_id": self._session_id,
                    "cleared_messages": cleared,
                })
                final_text = ""
                calibration = 1.0
                just_compacted = True
                force_compact = False
                continue

            step += 1
            logger.debug("Agent step %d", step)
            self._set_status(f"🧠 Reasoning (step {step})...")
            try:
                response = self._client.chat(messages, tools=tools or None)
            except AIClientError as exc:
                if (
                    compaction.is_context_overflow_error(exc)
                    and not just_compacted
                    and can_compact_reactively
                ):
                    logger.info("Context overflow reported by model; compacting and retrying")
                    force_compact = True
                    continue
                logger.error("Model call failed: %s", exc)
                return f"⚠️ Model error: {exc}"

            just_compacted = False
            actual_prompt = compaction.extract_prompt_tokens(response)
            if actual_prompt > 0 and estimated_raw > 0:
                calibration = max(0.5, min(2.5, actual_prompt / estimated_raw))

            choice = (response.get("choices") or [{}])[0]
            finish_reason = (choice.get("finish_reason") or "").strip().lower()
            msg = choice.get("message", {})
            content = msg.get("content") or ""
            tool_calls = msg.get("tool_calls") or []

            if content:
                final_text = content

            # Report real token usage (or a conservative estimate when an
            # OpenAI-compatible server omits it) for the live chat meter.
            parsed = token_usage.extract_token_usage(response)
            prompt_tokens = parsed.prompt_tokens
            completion_tokens = parsed.completion_tokens
            total_tokens = parsed.total_tokens
            usage_estimated = False
            if prompt_tokens <= 0:
                prompt_tokens = compaction.estimate_prompt_tokens(messages, tools or None)
                usage_estimated = True
            if completion_tokens <= 0:
                completion_parts: list[str] = []
                if content:
                    completion_parts.append(str(content))
                if tool_calls:
                    try:
                        completion_parts.append(json.dumps(tool_calls, ensure_ascii=False))
                    except (TypeError, ValueError):
                        completion_parts.append(str(tool_calls))
                completion_tokens = compaction.estimate_text_tokens(
                    "\n".join(completion_parts)
                )
                usage_estimated = True
            if total_tokens <= 0 or usage_estimated:
                total_tokens = prompt_tokens + completion_tokens
            cumulative_prompt += prompt_tokens
            cumulative_completion += completion_tokens
            cumulative_total += total_tokens
            usage = token_usage.TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                context_window=context_window,
                step=step,
                cumulative_prompt_tokens=cumulative_prompt,
                cumulative_completion_tokens=cumulative_completion,
                cumulative_total_tokens=cumulative_total,
                estimated=usage_estimated,
            )
            self._emit_usage(usage.to_dict())

            if not tool_calls:
                base = self._finalize_response(final_text or "(no response)", cmd_used, cmd_commands)
                if finish_reason == "length":
                    return f"{base}\n\n{TRUNCATION_MARKER}"
                return base

            messages.append({
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            })

            for tc in tool_calls:
                if self._is_cancelled():
                    self._set_cmd_status(False, "")
                    return "⏹️ Cancelled by user."

                tool_name, args, call_id = self._parse_tool_call(tc)
                canonical = _canonical_tool_name(tool_name)
                is_cmd = canonical == "run_command"
                cmd_text = str(args.get("command", "")).strip() if is_cmd else ""

                if is_cmd:
                    cmd_used = True
                    cmd_commands.append(cmd_text)
                    preview = _one_line(cmd_text)
                    self._set_cmd_status(True, preview)
                    self._on_status(f"🖥️ CMD tool: in use → {preview}")
                else:
                    self._on_status(f"🔧 Running tool: {tool_name}...")

                self._emit_tool_event({
                    "phase": "start",
                    "id": call_id,
                    "name": canonical,
                    "raw_name": tool_name,
                    "args": args,
                })
                started = time.perf_counter()
                try:
                    result = self._execute_tool(tool_name, args)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Tool '%s' crashed", tool_name)
                    result = {"ok": False, "error": str(exc)}
                finally:
                    if is_cmd:
                        self._set_cmd_status(False, "")
                        self._on_status("🖥️ CMD tool: not in use")

                duration_ms = int((time.perf_counter() - started) * 1000)
                ok = bool(result.get("ok", True)) if isinstance(result, dict) else True
                self._emit_tool_event({
                    "phase": "end",
                    "id": call_id,
                    "name": canonical,
                    "raw_name": tool_name,
                    "args": args,
                    "ok": ok,
                    "result": result,
                    "duration_ms": duration_ms,
                })

                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                })

    def _get_tools_for_mode(self, mode: str) -> list[dict]:
        # All tools are always visible — CMD tool included — regardless of mode.
        _ = mode
        registry = get_tool_registry()
        schemas = registry.to_openai_schema()

        schemas.extend([
            {
                "type": "function",
                "function": {
                    "name": "remember",
                    "description": "Save an important fact or user preference in persistent memory.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "value": {"type": "string"},
                        },
                        "required": ["key", "value"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "recall",
                    "description": "Recall a stored value from persistent memory.",
                    "parameters": {
                        "type": "object",
                        "properties": {"key": {"type": "string"}},
                        "required": ["key"],
                    },
                },
            },
        ])
        if not self._cfg_bool("allow_web_search", True):
            schemas = [
                schema
                for schema in schemas
                if (schema.get("function") or {}).get("name") not in _WEB_TOOL_NAMES
            ]
        return schemas

    def _parse_tool_call(self, tc: dict) -> tuple[str, dict, str]:
        fn = tc.get("function", {})
        name = fn.get("name", "")
        args_raw = fn.get("arguments", "{}")
        call_id = tc.get("id", f"call_{name}")
        try:
            args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        return name, args, call_id

    def _check_shell_command(self, args: dict, root) -> Optional[dict]:
        """Apply the shell approval gate/whitelist before running run_command.

        Returns an error dict when the command is denied, otherwise ``None``.
        Scope/path validation is left to the tool itself so obvious escapes
        keep their specific scope error before any approval prompt is shown.
        """
        from pathlib import Path

        from agent.audit import record_shell_decision
        from agent.shell_gate import (
            allow_command_for_project,
            evaluate_shell_command,
            normalize_shell_mode,
        )
        from agent.tools.scope import resolve_project_path
        from agent.tools.shell_tools import _outside_command_reference

        command = str(args.get("command") or "").strip()
        if not command:
            return None
        cwd_arg = str(args.get("cwd") or "").strip()
        try:
            root_path = Path(root)
            workdir = (
                resolve_project_path(cwd_arg, must_exist=True, root=root_path)
                if cwd_arg
                else root_path
            )
        except Exception:  # noqa: BLE001 — the tool reports the scope error
            return None
        # Outside-project references are rejected by the tool with a clearer
        # scope error; do not prompt for commands that cannot run anyway.
        if _outside_command_reference(command, root_path):
            return None

        raw_mode = self._config.get("shell_execution_mode", "always_ask")
        mode = normalize_shell_mode(raw_mode)
        decision = evaluate_shell_command(command, project_root=root_path, mode=mode)

        def _audit(decision_name: str, reason: str = "") -> None:
            try:
                record_shell_decision(
                    command,
                    cwd=str(workdir),
                    project_root=str(root_path),
                    mode=mode,
                    decision=decision_name,
                    reason=reason or decision.reason,
                )
            except Exception:  # noqa: BLE001
                logger.debug("Could not record shell decision", exc_info=True)

        if decision.action == "allow":
            # "whitelist" and "allowlist" are recorded distinctly from a
            # one-off user approval so the audit trail is easy to read.
            _audit(decision.source)
            return None

        if decision.action == "deny":
            _audit("deny")
            return {
                "ok": False,
                "code": "shell_denied",
                "error": f"Shell command denied: {decision.reason}",
            }

        # action == "ask": ask the user through the host callback.
        callback = self._shell_approval
        if not callable(callback):
            reason = "Shell command requires user approval, but no approval handler is available."
            _audit("deny", reason)
            return {"ok": False, "code": "shell_denied", "error": reason}
        request = {
            "command": command,
            "cwd": str(workdir),
            "project_root": str(root_path),
            "mode": mode,
            "reason": decision.reason,
        }
        try:
            answer = callback(request)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shell approval callback failed", exc_info=True)
            reason = f"Shell approval failed: {exc}"
            _audit("deny", reason)
            return {"ok": False, "code": "shell_denied", "error": reason}
        if isinstance(answer, bool):
            choice = "once" if answer else "deny"
        else:
            choice = str(answer or "deny").strip().lower()
        if choice in ("once", "allow", "allow_once"):
            _audit("allow")
            return None
        if choice in ("always", "allow_always"):
            saved = allow_command_for_project(root_path, command)
            _audit("always", "Approved always for this project." if saved else "Approved once (allowlist save failed).")
            return None
        _audit("deny", "Denied by user.")
        return {
            "ok": False,
            "code": "shell_denied",
            "error": "Shell command denied by the user.",
        }

    def _execute_tool(self, name: str, args: dict) -> dict:
        # Every AI tool call — memory, web, time, file, shell, code — requires a
        # valid project root; otherwise return a clear no-project error.
        root = get_project_root()
        if root is None:
            return no_project_error()
        if not isinstance(args, dict):
            args = {}

        name = _canonical_tool_name(name)
        allow_web = self._cfg_bool("allow_web_search", True)
        try:
            from agent.audit import record_tool_audit
            from agent.permissions import check_tool_permission

            decision = check_tool_permission(
                name,
                self._config.get("agent_permission_mode", "trusted"),
                allow_web=allow_web,
            )
        except Exception:  # noqa: BLE001
            decision = None
        if decision is not None and not decision.allowed:
            try:
                record_tool_audit(
                    name,
                    args,
                    allowed=False,
                    mode=decision.mode,
                    reason=decision.reason,
                    ok=False,
                    project_root=str(root),
                )
            except Exception:  # noqa: BLE001
                pass
            return {
                "ok": False,
                "error": decision.reason,
                "code": "permission_denied",
            }

        def _finish_tool(result_value: dict, *, ok: bool) -> dict:
            try:
                from agent.audit import record_tool_audit

                record_tool_audit(
                    name,
                    args,
                    allowed=True,
                    mode=getattr(decision, "mode", "trusted"),
                    ok=ok,
                    project_root=str(root),
                )
            except Exception:  # noqa: BLE001
                pass
            return result_value

        with project_root_scope(root):
            if name == "remember":
                res = remember(args.get("key", ""), args.get("value", ""))
                return _finish_tool(res, ok=bool(res.get("ok", False)))
            if name == "recall":
                res = recall(args.get("key", ""))
                return _finish_tool(res, ok=bool(res.get("ok", False)))

            if (
                name in _WEB_TOOL_NAMES
                and not allow_web
                and getattr(decision, "mode", "") != "full"
            ):
                return {
                    "ok": False,
                    "error": "Web access is disabled. Enable “Allow AI to search the web” in Settings → AI.",
                }
            registry = get_tool_registry()
            tool = registry.get(name)
            if not tool:
                return {"ok": False, "error": f"Unknown tool: {name}"}

            # Shell commands pass through the approval gate/whitelist before
            # running; every other tool runs under the permission policy above.
            if name == "run_command":
                gate_error = self._check_shell_command(args, root)
                if gate_error is not None:
                    return _finish_tool(gate_error, ok=False)
            try:
                result = tool.run(**args)
                value = result if isinstance(result, dict) else {"ok": True, "result": result}
                return _finish_tool(value, ok=bool(value.get("ok", True)))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Tool '%s' failed", name)
                value = {"ok": False, "error": str(exc), "code": getattr(exc, "code", "error")}
                return _finish_tool(value, ok=False)
