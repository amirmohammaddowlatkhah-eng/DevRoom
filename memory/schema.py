"""
Pydantic schemas for memory data.
Ensures that JSON files on disk are well-formed and versioned.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


SCHEMA_VERSION = 1


class UserPreferences(BaseModel):
    preferred_languages: list[str] = Field(default_factory=lambda: ["python"])
    preferred_frameworks: list[str] = Field(default_factory=list)
    coding_style: str = "clean, typed"
    naming_convention: str = "snake_case"
    notes: str = ""


class ProjectRef(BaseModel):
    id: str
    name: str
    path: str
    last_opened: str = ""


class LearnedPattern(BaseModel):
    pattern: str
    context: str = ""
    timestamp: str = ""


class GlobalMemory(BaseModel):
    version: int = SCHEMA_VERSION
    user_preferences: UserPreferences = Field(default_factory=UserPreferences)
    projects: list[ProjectRef] = Field(default_factory=list)
    learned_patterns: list[LearnedPattern] = Field(default_factory=list)
    kv: dict[str, Any] = Field(default_factory=dict)  # arbitrary key-value store


class Message(BaseModel):
    role: str  # "user" | "assistant" | "system" | "tool"
    content: str
    timestamp: str = ""
    tool_calls: Optional[list[dict]] = None
    tool_call_id: Optional[str] = None


class WorkspaceState(BaseModel):
    path: str = ""
    files_created: list[str] = Field(default_factory=list)
    files_modified: list[str] = Field(default_factory=list)


class ConversationMemory(BaseModel):
    version: int = SCHEMA_VERSION
    id: str
    created_at: str = ""
    updated_at: str = ""
    title: str = "Untitled"
    messages: list[Message] = Field(default_factory=list)
    workspace: WorkspaceState = Field(default_factory=WorkspaceState)
    summary: str = ""