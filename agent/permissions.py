"""Tool permission policy for the AI agent.

Three modes are supported (configured via ``agent_permission_mode``):

* ``safe``    — read-only tools only. File edits, shell commands and web tools
                are refused with a clear explanation.
* ``trusted`` — default: read/write/shell tools run, web tools follow the
                existing ``allow_web_search`` setting.
* ``full``    — every tool, including web access, is allowed.

The policy is evaluated inside :meth:`AgentLoop._execute_tool` before a tool
runs and its decisions are written to the audit log (``agent.audit``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PERMISSION_MODES = ("safe", "trusted", "full")
DEFAULT_MODE = "trusted"

WEB_TOOLS = frozenset({"web_search", "web_fetch"})
SHELL_TOOLS = frozenset({"run_command", "debug_run", "run_tests"})
WRITE_TOOLS = frozenset({
    "create_file",
    "write_file",
    "apply_edit",
    "edit_file_lines",
    "move_path",
    "copy_path",
    "delete_file",
    "make_dir",
    "replace_in_files",
    "remember",
    "remember_project",
})
READ_ONLY_TOOLS = frozenset({
    "read_file",
    "read_file_lines",
    "list_dir",
    "get_file_info",
    "diff_files",
    "find_files",
    "search_code",
    "search_knowledge",
    "get_project_tree",
    "analyze_project",
    "analyze_code",
    "list_symbols",
    "find_symbol",
    "check_syntax",
    "git_status",
    "git_diff",
    "git_log",
    "git_show",
    "get_current_time",
    "calculate_time",
    "get_environment_info",
    "recall",
    "recall_project",
})


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    mode: str
    category: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "mode": self.mode,
            "category": self.category,
            "reason": self.reason,
        }


def normalize_mode(mode: Any) -> str:
    value = str(mode or DEFAULT_MODE).strip().lower()
    return value if value in PERMISSION_MODES else DEFAULT_MODE


def tool_category(tool_name: str) -> str:
    name = str(tool_name or "")
    if name in WEB_TOOLS:
        return "web"
    if name in SHELL_TOOLS:
        return "shell"
    if name in WRITE_TOOLS:
        return "write"
    if name in READ_ONLY_TOOLS:
        return "read"
    return "unknown"


def check_tool_permission(
    tool_name: str,
    mode: Any = DEFAULT_MODE,
    *,
    allow_web: bool = True,
) -> PermissionDecision:
    """Decide whether *tool_name* may run under *mode*."""
    normalized = normalize_mode(mode)
    category = tool_category(tool_name)
    if category == "read":
        return PermissionDecision(True, normalized, category)
    if category == "web":
        if normalized == "full":
            return PermissionDecision(True, normalized, category)
        if normalized == "safe":
            return PermissionDecision(
                False,
                normalized,
                category,
                "Web tools are blocked in Safe mode. Switch Agent permissions to Trusted or Full in Settings → AI.",
            )
        if not allow_web:
            return PermissionDecision(
                False,
                normalized,
                category,
                "Web access is disabled. Enable “Allow AI to search the web” in Settings → AI.",
            )
        return PermissionDecision(True, normalized, category)
    if category in ("write", "shell"):
        if normalized == "safe":
            return PermissionDecision(
                False,
                normalized,
                category,
                f"'{tool_name}' is blocked in Safe mode (read-only). Switch Agent permissions to Trusted or Full in Settings → AI.",
            )
        return PermissionDecision(True, normalized, category)
    # Unknown tools: allow only in full mode; otherwise deny clearly.
    if normalized == "full":
        return PermissionDecision(True, normalized, category)
    return PermissionDecision(
        False,
        normalized,
        category,
        f"Tool '{tool_name}' is not allowed in {normalized} mode.",
    )
