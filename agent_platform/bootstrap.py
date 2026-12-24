"""Composition root for the standalone Agent workspace."""
from __future__ import annotations

from pathlib import Path

from agent_platform.application.ports import AgentEngine
from agent_platform.application.service import AgentService
from agent_platform.infrastructure.json_repository import JsonConversationRepository
from agent_platform.infrastructure.scaffold_engine import ScaffoldEngine


def create_agent_service(
    data_dir: str | Path | None = None,
    engine: AgentEngine | None = None,
) -> AgentService:
    """Build the default Agent stack.

    ``data_dir`` defaults to ``%APPDATA%/DevRoom/agent`` (resolved lazily via
    ``app.constants``) and ``engine`` defaults to the offline preview engine.
    Both are injectable so tests and future runtimes can swap them cleanly.
    """
    if data_dir is None:
        from app.constants import AGENT_DATA_DIR

        base = AGENT_DATA_DIR
    else:
        base = Path(data_dir)
    repository = JsonConversationRepository(base / "conversations.json")
    return AgentService(repository, engine or ScaffoldEngine())
