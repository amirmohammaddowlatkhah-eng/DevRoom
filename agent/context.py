"""
Context manager for the agent.
Collects the relevant context (active file, open tabs, selection, recent errors)
and trims it to fit within the model's token budget.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# Rough character budget (leaves room for the model's own reasoning)
DEFAULT_CHAR_BUDGET = 12_000


@dataclass
class ContextSnapshot:
    """A snapshot of the current IDE state for the model."""
    active_file: str = ""
    active_content: str = ""
    open_tabs: list[str] = field(default_factory=list)
    selection: str = ""
    recent_errors: list[str] = field(default_factory=list)
    project_root: str = ""

    def to_prompt(self, char_budget: int = DEFAULT_CHAR_BUDGET) -> str:
        """Render this snapshot into a prompt fragment, trimming to budget."""
        parts: list[str] = []

        if self.project_root:
            parts.append(f"Project root: {self.project_root}")

        if self.open_tabs:
            parts.append("Open files:\n" + "\n".join(f"  - {t}" for t in self.open_tabs))

        if self.active_file:
            parts.append(f"Active file: {self.active_file}")

        if self.selection:
            parts.append(f"Current selection:\n```python\n{self.selection}\n```")

        if self.active_content:
            # Trim if too long: keep head and tail
            content = self.active_content
            if len(content) > char_budget:
                half = char_budget // 2
                content = content[:half] + "\n... [truncated] ...\n" + content[-half:]
            parts.append(f"Active file content:\n```python\n{content}\n```")

        if self.recent_errors:
            errors_text = "\n".join(self.recent_errors[-5:])
            parts.append(f"Recent errors:\n```\n{errors_text}\n```")

        return "\n\n".join(parts)


class ContextManager:
    """Tracks context across the session and produces snapshots."""

    def __init__(self) -> None:
        self._snapshot = ContextSnapshot()
        self._errors: list[str] = []

    # ── updates ──────────────────────────────────────────────────────────
    def set_active_file(self, path: str, content: str) -> None:
        self._snapshot.active_file = path
        self._snapshot.active_content = content

    def set_open_tabs(self, tabs: list[str]) -> None:
        self._snapshot.open_tabs = list(tabs)

    def set_selection(self, text: str) -> None:
        self._snapshot.selection = text or ""

    def set_project_root(self, root: str) -> None:
        self._snapshot.project_root = root

    def add_error(self, error: str) -> None:
        if error:
            self._errors.append(error)
            self._errors = self._errors[-10:]
            self._snapshot.recent_errors = list(self._errors)

    def clear_errors(self) -> None:
        self._errors.clear()
        self._snapshot.recent_errors = []

    # ── snapshot ─────────────────────────────────────────────────────────
    def snapshot(self) -> ContextSnapshot:
        return self._snapshot

    def to_prompt(self, char_budget: int = DEFAULT_CHAR_BUDGET) -> str:
        return self._snapshot.to_prompt(char_budget)


# Singleton
_ctx: ContextManager | None = None


def get_context() -> ContextManager:
    global _ctx
    if _ctx is None:
        _ctx = ContextManager()
    return _ctx