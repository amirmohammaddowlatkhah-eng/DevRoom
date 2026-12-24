"""
Role-based access control (RBAC) and permission policy for DevRoom Team.
Roles: Owner, Admin, Developer, Reviewer, Viewer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Role(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    DEVELOPER = "developer"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class Action(str, Enum):
    VIEW_FILE = "file.view"
    EDIT_FILE = "file.edit"
    SEND_CHAT = "chat.send"
    SEND_FILE = "file.send"
    RECEIVE_FILE = "file.receive"
    DELETE_FILE = "file.delete"
    MANAGE_WORKSPACE = "workspace.manage"
    RUN_TOOL = "tool.run"
    USE_AI = "ai.use"
    MANAGE_MEMBERS = "members.manage"
    MANAGE_SETTINGS = "settings.manage"
    VIEW_AUDIT_LOG = "audit.view"
    CREATE_BACKUP = "backup.create"
    RESTORE_BACKUP = "backup.restore"
    # Voice & video rooms
    JOIN_VOICE = "voice.join"
    SEND_VOICE = "voice.send"
    SEND_VIDEO = "video.send"
    SHARE_SCREEN = "screen.share"


_ROLE_ACTIONS: dict[Role, set[Action]] = {
    Role.OWNER: set(Action),
    Role.ADMIN: {
        Action.VIEW_FILE,
        Action.EDIT_FILE,
        Action.SEND_CHAT,
        Action.SEND_FILE,
        Action.RECEIVE_FILE,
        Action.DELETE_FILE,
        Action.MANAGE_WORKSPACE,
        Action.RUN_TOOL,
        Action.USE_AI,
        Action.MANAGE_MEMBERS,
        Action.MANAGE_SETTINGS,
        Action.VIEW_AUDIT_LOG,
        Action.CREATE_BACKUP,
        Action.RESTORE_BACKUP,
        Action.JOIN_VOICE,
        Action.SEND_VOICE,
        Action.SEND_VIDEO,
        Action.SHARE_SCREEN,
    },
    Role.DEVELOPER: {
        Action.VIEW_FILE,
        Action.EDIT_FILE,
        Action.SEND_CHAT,
        Action.SEND_FILE,
        Action.RECEIVE_FILE,
        Action.RUN_TOOL,
        Action.USE_AI,
        Action.CREATE_BACKUP,
        Action.JOIN_VOICE,
        Action.SEND_VOICE,
        Action.SEND_VIDEO,
        Action.SHARE_SCREEN,
    },
    Role.REVIEWER: {
        Action.VIEW_FILE,
        Action.SEND_CHAT,
        Action.SEND_FILE,
        Action.RECEIVE_FILE,
        Action.USE_AI,
        Action.VIEW_AUDIT_LOG,
        Action.JOIN_VOICE,
        Action.SEND_VOICE,
        Action.SEND_VIDEO,
        Action.SHARE_SCREEN,
    },
    Role.VIEWER: {
        Action.VIEW_FILE,
        Action.SEND_CHAT,
        Action.RECEIVE_FILE,
        Action.JOIN_VOICE,
        Action.SEND_VOICE,
    },
}


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason: str = ""


@dataclass
class MemberAccess:
    member_id: str
    role: Role = Role.VIEWER
    custom_grants: set[Action] = field(default_factory=set)
    custom_denies: set[Action] = field(default_factory=set)

    def effective_actions(self) -> set[Action]:
        base = set(_ROLE_ACTIONS.get(self.role, set()))
        base.update(self.custom_grants)
        base.difference_update(self.custom_denies)
        return base


class PermissionPolicy:
    """Evaluates whether a team member is permitted to execute an action."""

    def __init__(self, members: Optional[dict[str, MemberAccess]] = None) -> None:
        self._members: dict[str, MemberAccess] = dict(members or {})

    def set_member_role(self, member_id: str, role: Role | str) -> None:
        r = role if isinstance(role, Role) else Role(str(role).lower())
        current = self._members.get(member_id)
        if current is None:
            self._members[member_id] = MemberAccess(member_id=member_id, role=r)
        else:
            self._members[member_id] = MemberAccess(
                member_id=member_id,
                role=r,
                custom_grants=set(current.custom_grants),
                custom_denies=set(current.custom_denies),
            )

    def get_role(self, member_id: str) -> Optional[Role]:
        entry = self._members.get(member_id)
        return entry.role if entry else None

    def grant(self, member_id: str, action: Action | str) -> None:
        act = action if isinstance(action, Action) else Action(str(action))
        entry = self._ensure_member(member_id)
        entry.custom_denies.discard(act)
        entry.custom_grants.add(act)

    def revoke(self, member_id: str, action: Action | str) -> None:
        act = action if isinstance(action, Action) else Action(str(action))
        entry = self._ensure_member(member_id)
        entry.custom_grants.discard(act)
        entry.custom_denies.add(act)

    def _ensure_member(self, member_id: str) -> MemberAccess:
        if member_id not in self._members:
            self._members[member_id] = MemberAccess(member_id=member_id, role=Role.VIEWER)
        return self._members[member_id]

    def check(self, member_id: str, action: Action | str) -> PermissionDecision:
        act = action if isinstance(action, Action) else Action(str(action))
        entry = self._members.get(member_id)
        if entry is None:
            return PermissionDecision(False, f"Member '{member_id}' is not in the team.")

        # Owner cannot be locked out of core ownership actions
        if entry.role == Role.OWNER:
            return PermissionDecision(True, "Owner access granted.")

        if act in entry.custom_denies:
            return PermissionDecision(False, f"Action '{act.value}' is explicitly denied for '{member_id}'.")

        if act in entry.effective_actions():
            return PermissionDecision(True, "Allowed by role/policy.")

        return PermissionDecision(
            False,
            f"Role '{entry.role.value}' is not permitted to perform '{act.value}'.",
        )

    def can(self, member_id: str, action: Action | str) -> bool:
        return self.check(member_id, action).allowed
