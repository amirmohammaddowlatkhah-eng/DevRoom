"""
Tool registry.
Holds all available tools with their OpenAI-style schema.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict           # JSON schema for parameters
    run: Callable[..., Any]
    requires_confirmation: bool = False

    def to_openai(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def to_openai_schema(self) -> list[dict]:
        return [t.to_openai() for t in self._tools.values()]


_registry: Optional[ToolRegistry] = None


def get_tool_registry() -> ToolRegistry:
    """Return the global registry, populating it on first call."""
    global _registry
    if _registry is None:
        _registry = ToolRegistry()
        from agent.tools import (
            code_tools,
            file_tools,
            git_tools,
            knowledge_tools,
            project_tools,
            search_tools,
            shell_tools,
            time_tools,
        )

        file_tools.register_all(_registry)
        shell_tools.register_all(_registry)
        project_tools.register_all(_registry)
        search_tools.register_all(_registry)
        knowledge_tools.register_all(_registry)
        code_tools.register_all(_registry)
        git_tools.register_all(_registry)
        time_tools.register_all(_registry)
    return _registry