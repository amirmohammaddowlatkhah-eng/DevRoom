"""Agent tools for local project knowledge (RAG search + long-term memory)."""
from __future__ import annotations

from agent.project_memory import recall_project, remember_project
from agent.rag import LocalProjectIndex
from agent.tools.registry import Tool, ToolRegistry
from agent.tools.scope import require_project_root


def _search_knowledge(query: str = "", top_k: int = 5, **_kwargs) -> dict:
    try:
        root = require_project_root()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "code": getattr(exc, "code", "error")}
    query = str(query or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    try:
        index = LocalProjectIndex(root)
        refresh = index.refresh()
        hits = index.search(query, top_k=max(1, min(int(top_k or 5), 20)))
        return {
            "ok": True,
            "root": str(root),
            "index": {**index.stats(), **refresh},
            "results": [h.to_dict() for h in hits],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _remember_project(key: str = "", value: str = "", kind: str = "note", **_kwargs) -> dict:
    return remember_project(key, value, kind)


def _recall_project(key: str = "", **_kwargs) -> dict:
    return recall_project(key)


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="search_knowledge",
        description=(
            "Semantic-style local search over the project's indexed files (lexical RAG). "
            "Use it to find relevant code/docs for a question instead of guessing files."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for"},
                "top_k": {"type": "integer", "description": "Maximum results (default 5)"},
            },
            "required": ["query"],
        },
        run=_search_knowledge,
    ))
    registry.register(Tool(
        name="remember_project",
        description=(
            "Save a durable project fact (decision, architecture, pattern, preference, fix) "
            "in long-term project memory shared across sessions."
        ),
        parameters={
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
                "kind": {
                    "type": "string",
                    "enum": ["note", "decision", "architecture", "pattern", "preference", "fix"],
                },
            },
            "required": ["key", "value"],
        },
        run=_remember_project,
    ))
    registry.register(Tool(
        name="recall_project",
        description="Recall a saved long-term project memory entry by key.",
        parameters={
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        },
        run=_recall_project,
    ))
