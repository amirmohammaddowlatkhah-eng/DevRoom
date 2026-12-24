"""
Follow Member controller for DevRoom Team.
Allows a user to lock onto a teammate's active file & cursor position and stop following anytime.
"""
from __future__ import annotations

from typing import Callable, Optional

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.presence.tracker import MemberCursorState, PresenceTracker, get_presence_tracker


class FollowController:
    """Tracks the followed member and emits navigation requests when their location updates."""

    def __init__(
        self,
        *,
        manager: Optional[TeamManager] = None,
        tracker: Optional[PresenceTracker] = None,
        on_navigate: Optional[Callable[[str, int, int], None]] = None,
    ) -> None:
        self._manager = manager or get_team_manager()
        self._tracker = tracker or get_presence_tracker()
        self._on_navigate = on_navigate
        self._followed_member_id: str = ""

        get_bus().subscribe("team.presence.updated", self._on_presence_updated)
        get_bus().subscribe("team.member.left", self._on_member_left)
        get_bus().subscribe("team.state_changed", self._on_state_changed)

    @property
    def followed_member_id(self) -> str:
        return self._followed_member_id

    @property
    def is_following(self) -> bool:
        return bool(self._followed_member_id)

    def set_navigator(self, callback: Callable[[str, int, int], None]) -> None:
        self._on_navigate = callback

    def follow(self, member_id: str) -> bool:
        if not member_id or member_id == self._manager.state.local_member_id:
            return False
        if not self._manager.state.get_member(member_id):
            return False
        self._followed_member_id = member_id
        get_bus().publish(
            "team.follow.changed",
            {"followed_member_id": member_id},
            source="presence.follow",
        )
        self._sync_now()
        return True

    def unfollow(self) -> None:
        if not self._followed_member_id:
            return
        self._followed_member_id = ""
        get_bus().publish(
            "team.follow.changed",
            {"followed_member_id": ""},
            source="presence.follow",
        )

    def _sync_now(self) -> None:
        if not self._followed_member_id or not self._on_navigate:
            return
        cur: Optional[MemberCursorState] = self._tracker.get_member_cursor(self._followed_member_id)
        if cur and cur.file_rel_path:
            self._on_navigate(cur.file_rel_path, cur.line, cur.col)
            return
        prof = self._manager.state.get_member(self._followed_member_id)
        if prof and prof.current_file:
            self._on_navigate(prof.current_file, 1, 1)

    def _on_presence_updated(self, event: Event) -> None:
        mid = str(event.payload.get("member_id") or "")
        if self._followed_member_id and (not mid or mid == self._followed_member_id):
            self._sync_now()

    def _on_member_left(self, event: Event) -> None:
        mid = str(event.payload.get("member_id") or "")
        if mid and mid == self._followed_member_id:
            self.unfollow()

    def _on_state_changed(self, _event: Event) -> None:
        if not self._manager.state.is_active:
            self.unfollow()


_follow_controller: Optional[FollowController] = None


def get_follow_controller() -> FollowController:
    global _follow_controller
    if _follow_controller is None:
        _follow_controller = FollowController()
    return _follow_controller
