"""
Agentic loop.
1. Sends messages + conversation history + IDE context to the model
2. Executes tool calls immediately (NO confirmation prompts, no restrictions)
3. Feeds results back to the model until a final answer is produced
4. Reports live whether the CMD tool is currently in use
"""
from __future__ import annotations

import json
import logging
import re
from typing import Callable, Optional

from agent.context import get_context
from agent.memory import recall, remember
from agent.prompt_builder import build_system_prompt
from agent.tools.registry import get_tool_registry
from ai.client import AIClientError, LlamaClient
from app.config import get_config
from app.constants import AIEditorMode, ToolMode

logger = logging.getLogger(__name__)

MAX_STEPS = 30
TRUNCATION_MARKER = "[TRUNCATED_BY_TOKENS]"

ConfirmCallback = Callable[[str, dict], bool]
StatusCallback = Callable[[str], None]
CmdStatusCallback = Callable[[bool, str], None]

# Names the model might use for the CMD tool; all map to `run_command`.
CMD_TOOL_ALIASES = {
    "run_command", "cmd", "cmd_run", "run_cmd", "shell", "terminal",
    "execute_command", "exec", "powershell", "bash",
}

_CMD_STATUS_LINE_RE = re.compile(r"(?im)^[ \t]*(?:🖥️\s*)?CMD\s*tool\s*:.*(?:\r?\n)?")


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
        on_status: Optional[StatusCallback] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        on_cmd_status: Optional[CmdStatusCallback] = None,
    ) -> None:
        self._client = client
        # Kept for backward compatibility; tools are always auto-approved now.
        self._confirm = confirm
        self._on_status = on_status or (lambda msg: None)
        self._is_cancelled = is_cancelled or (lambda: False)
        self._on_cmd_status = on_cmd_status or (lambda active, cmd: None)
        self._config = get_config()

    def _set_cmd_status(self, active: bool, command: str = "") -> None:
        try:
            self._on_cmd_status(active, command)
        except Exception:  # noqa: BLE001
            logger.debug("cmd status callback failed", exc_info=True)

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

    def run(self, user_message: str, history: Optional[list[dict]] = None) -> str:
        """
        Process one user message with optional prior chat history.
        Returns the model's final text response.
        """
        mode = self._config.get("ai_editor_mode", AIEditorMode.CHAT.value)
        system = build_system_prompt(mode)
        ctx = get_context().to_prompt()
        if ctx:
            system += "\n\nCurrent IDE Context:\n" + ctx

        messages: list[dict] = [{"role": "system", "content": system}]
        if history:
            for m in history[-12:]:
                if m.get("role") in ("user", "assistant") and m.get("content"):
                    messages.append({"role": m["role"], "content": m["content"]})

        if not messages or messages[-1].get("content") != user_message:
            messages.append({"role": "user", "content": user_message})

        # Always expose every tool (CMD, files, web, code, memory) — no restrictions.
        tools = self._get_tools_for_mode(self._config.get("tool_mode", ToolMode.AUTO.value))

        final_text = ""
        cmd_used = False
        cmd_commands: list[str] = []

        for step in range(MAX_STEPS):
            if self._is_cancelled():
                return "⏹️ Cancelled by user."

            logger.debug("Agent step %d", step + 1)
            self._on_status(f"🧠 Reasoning (step {step + 1}/{MAX_STEPS})...")
            try:
                response = self._client.chat(messages, tools=tools or None)
            except AIClientError as exc:
                logger.error("Model call failed: %s", exc)
                return f"⚠️ Model error: {exc}"

            choice = (response.get("choices") or [{}])[0]
            finish_reason = (choice.get("finish_reason") or "").strip().lower()
            msg = choice.get("message", {})
            content = msg.get("content") or ""
            tool_calls = msg.get("tool_calls") or []

            if content:
                final_text = content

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

                try:
                    result = self._execute_tool(tool_name, args)
                finally:
                    if is_cmd:
                        self._set_cmd_status(False, "")
                        self._on_status("🖥️ CMD tool: not in use")

                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                })

        logger.warning("Agent hit MAX_STEPS=%d", MAX_STEPS)
        base = self._finalize_response(
            final_text or "⚠️ Reached maximum reasoning steps.", cmd_used, cmd_commands
        )
        return f"{base}\n\n{TRUNCATION_MARKER}"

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

    def _execute_tool(self, name: str, args: dict) -> dict:
        if name == "remember":
            return remember(args.get("key", ""), args.get("value", ""))
        if name == "recall":
            return recall(args.get("key", ""))

        name = _canonical_tool_name(name)
        registry = get_tool_registry()
        tool = registry.get(name)
        if not tool:
            return {"ok": False, "error": f"Unknown tool: {name}"}

        # No confirmation checks: every tool runs immediately with full access.
        try:
            result = tool.run(**args)
            return result if isinstance(result, dict) else {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Tool '%s' failed", name)
            return {"ok": False, "error": str(exc)}
