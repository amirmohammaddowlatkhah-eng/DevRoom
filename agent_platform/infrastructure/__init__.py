"""Infrastructure adapters for the standalone Agent workspace."""
from __future__ import annotations

from agent_platform.infrastructure.json_repository import (
    SCHEMA_VERSION,
    JsonConversationRepository,
)
from agent_platform.infrastructure.scaffold_engine import ScaffoldEngine

__all__ = [
    "JsonConversationRepository",
    "SCHEMA_VERSION",
    "ScaffoldEngine",
]
