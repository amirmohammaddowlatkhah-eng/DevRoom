"""
Team session state and member profile models for DevRoom Team.
No fixed personal color is pre-assigned to any member or owner; colors are user-selectable.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from team.permissions import Role


class TeamConnectionMode(str, Enum):
    OFFLINE = "offline"
    HOSTING = "hosting"
    CLIENT = "client"
    RECONNECTING = "reconnecting"


@dataclass
class TeamMemberProfile:
    member_id: str
    display_name: str
    role: Role = Role.DEVELOPER
    color: str = ""
    avatar: str = ""
    online: bool = True
    muted: bool = False
    watch_allowed: bool = True
    activity_status: str = "idle"  # "idle" | "viewing" | "editing"
    current_file: str = ""
    opened_files: list[str] = field(default_factory=list)
    joined_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "display_name": self.display_name,
            "role": self.role.value if isinstance(self.role, Role) else str(self.role),
            "color": self.color,
            "avatar": self.avatar,
            "online": self.online,
            "muted": self.muted,
            "watch_allowed": self.watch_allowed,
            "activity_status": self.activity_status,
            "current_file": self.current_file,
            "opened_files": list(self.opened_files),
            "joined_at": self.joined_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TeamMemberProfile":
        raw_role = str(data.get("role") or Role.VIEWER.value).lower()
        try:
            role = Role(raw_role)
        except ValueError:
            role = Role.VIEWER
        return cls(
            member_id=str(data.get("member_id") or ""),
            display_name=str(data.get("display_name") or "Member"),
            role=role,
            color=str(data.get("color") or ""),
            avatar=str(data.get("avatar") or ""),
            online=bool(data.get("online", True)),
            muted=bool(data.get("muted", False)),
            watch_allowed=bool(data.get("watch_allowed", True)),
            activity_status=str(data.get("activity_status") or "idle"),
            current_file=str(data.get("current_file") or ""),
            opened_files=list(data.get("opened_files") or []),
            joined_at=float(data.get("joined_at", time.time())),
        )


@dataclass
class SessionInfo:
    session_id: str
    session_name: str
    host_id: str
    bind_ip: str
    port: int
    requires_password: bool = False
    created_at: float = field(default_factory=time.time)


class TeamSessionState:
    """Thread-safe state container for the active LAN team session."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._mode: TeamConnectionMode = TeamConnectionMode.OFFLINE
        self._session: Optional[SessionInfo] = None
        self._local_member_id: str = ""
        self._local_token: str = ""
        self._members: dict[str, TeamMemberProfile] = {}

    @property
    def mode(self) -> TeamConnectionMode:
        with self._lock:
            return self._mode

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._mode in (
                TeamConnectionMode.HOSTING,
                TeamConnectionMode.CLIENT,
                TeamConnectionMode.RECONNECTING,
            )

    @property
    def session(self) -> Optional[SessionInfo]:
        with self._lock:
            return self._session

    @property
    def local_member_id(self) -> str:
        with self._lock:
            return self._local_member_id

    @property
    def local_token(self) -> str:
        with self._lock:
            return self._local_token

    def start(
        self,
        *,
        mode: TeamConnectionMode,
        session: SessionInfo,
        local_member: TeamMemberProfile,
        token: str,
    ) -> None:
        with self._lock:
            self._mode = mode
            self._session = session
            self._local_member_id = local_member.member_id
            self._local_token = token
            self._members = {local_member.member_id: local_member}

    def set_mode(self, mode: TeamConnectionMode) -> None:
        with self._lock:
            self._mode = mode

    def reset(self) -> None:
        with self._lock:
            self._mode = TeamConnectionMode.OFFLINE
            self._session = None
            self._local_member_id = ""
            self._local_token = ""
            self._members.clear()

    def upsert_member(self, profile: TeamMemberProfile) -> None:
        with self._lock:
            self._members[profile.member_id] = profile

    def remove_member(self, member_id: str) -> Optional[TeamMemberProfile]:
        with self._lock:
            return self._members.pop(member_id, None)

    def get_member(self, member_id: str) -> Optional[TeamMemberProfile]:
        with self._lock:
            return self._members.get(member_id)

    def members(self) -> list[TeamMemberProfile]:
        with self._lock:
            return list(self._members.values())
