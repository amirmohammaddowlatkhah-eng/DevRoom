"""Top-level sections of DevRoom."""
from __future__ import annotations

from enum import Enum


class AppSection(str, Enum):
    """The two independent workspaces hosted by the application shell."""

    IDE = "ide"
    AGENT = "agent"

    @property
    def display_name(self) -> str:
        return "IDE" if self is AppSection.IDE else "Agent"

    @classmethod
    def coerce(cls, value: object, default: "AppSection | None" = None) -> "AppSection":
        """Best-effort conversion from persisted strings or enum values."""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except (ValueError, AttributeError):
            return default or cls.IDE
