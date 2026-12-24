"""
Real-time member presence tracker for DevRoom Team.
Tracks:
- Opened files vs. actively Editing file per member
- Remote cursor positions & selection ranges per relative file path
- File-level color indicators (filled dot = editing, hollow dot = opened)
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.events import Event, get_bus
from core.workspace import get_workspace
from team.manager import TeamManager, get_team_manager
from team.protocol import MessageEnvelope, MessageType, create_message
from team.session import TeamMemberProfile


@dataclass
class MemberCursorState:
    member_id: str
    display_name: str
    color: str
    file_rel_path: str
    line: int = 1
    col: int = 1
    sel_start: int = 0
    sel_end: int = 0
    is_editing: bool = False
    updated_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class FilePresenceIndicator:
    member_id: str
    display_name: str
    color: str
    is_editing: bool  # True -> filled dot (●), False -> hollow dot (○)


def to_workspace_rel_path(file_path: str | Path) -> str:
    """Normalize a local path relative to the active workspace root (or filename fallback)."""
    p = Path(file_path)
    bases: list[Path] = []
    ws = get_workspace()
    if ws.is_open and ws.root:
        bases.append(Path(ws.root))
    # Files opened from the "Main project" tab live in the shared/mirror root,
    # which is normally outside the local workspace; use the same relative path
    # so edits sync with the host's project tree.
    try:
        from team.project_sync import get_shared_project_root

        shared_root = get_shared_project_root()
        if shared_root is not None:
            bases.append(Path(shared_root))
    except Exception:  # noqa: BLE001
        pass
    for base in bases:
        try:
            return p.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            continue
    return p.name


class PresenceTracker:
    """Maintains live presence states across the active LAN team session."""

    def __init__(self, manager: Optional[TeamManager] = None) -> None:
        self._manager = manager or get_team_manager()
        self._lock = threading.RLock()
        self._cursors: dict[str, MemberCursorState] = {}
        self._local_opened: set[str] = set()
        self._local_editing_file: str = ""
        self._local_active_file: str = ""

        self._manager.add_message_listener(self._on_network_message)
        get_bus().subscribe("team.state_changed", self._on_team_state_changed)

    def _on_team_state_changed(self, _event: Event) -> None:
        if not self._manager.state.is_active:
            with self._lock:
                self._cursors.clear()
                self._local_opened.clear()
                self._local_editing_file = ""
                self._local_active_file = ""
            get_bus().publish("team.presence.updated", {}, source="presence.tracker")
            return

        active_ids = {m.member_id for m in self._manager.state.members()}
        with self._lock:
            stale = [mid for mid in self._cursors if mid not in active_ids]
            for mid in stale:
                del self._cursors[mid]
        get_bus().publish("team.presence.updated", {}, source="presence.tracker")

    def _on_network_message(self, env: MessageEnvelope) -> None:
        if env.msg_type == MessageType.MEMBER_LEFT.value:
            mid = str(env.payload.get("member_id") or "")
            if mid:
                with self._lock:
                    self._cursors.pop(mid, None)
                get_bus().publish("team.presence.updated", {}, source="presence.tracker")
            return

        if env.msg_type == MessageType.MEMBER_COLOR_CHANGED.value:
            mid = str(env.payload.get("member_id") or "")
            color = str(env.payload.get("color") or "")
            with self._lock:
                cur = self._cursors.get(mid)
                if cur:
                    cur.color = color
            get_bus().publish("team.presence.updated", {}, source="presence.tracker")
            return

        if env.msg_type != MessageType.PRESENCE_UPDATE.value:
            return

        mid = env.sender_id
        if mid == self._manager.state.local_member_id:
            return

        payload = env.payload
        prof = self._manager.state.get_member(mid)
        display_name = str(payload.get("display_name") or (prof.display_name if prof else mid))
        color = str(payload.get("color") or (prof.color if prof else ""))
        active_file = str(payload.get("active_file") or "")
        opened_files = [str(x) for x in (payload.get("opened_files") or [])]
        is_editing = bool(payload.get("is_editing", False))
        line = max(1, int(payload.get("line", 1)))
        col = max(1, int(payload.get("col", 1)))
        sel_start = max(0, int(payload.get("sel_start", 0)))
        sel_end = max(0, int(payload.get("sel_end", 0)))

        if prof:
            updated_prof = TeamMemberProfile.from_dict({
                **prof.to_dict(),
                "color": color or prof.color,
                "activity_status": "editing" if is_editing else ("viewing" if active_file else "idle"),
                "current_file": active_file,
                "opened_files": opened_files,
            })
            self._manager.state.upsert_member(updated_prof)

        with self._lock:
            self._cursors[mid] = MemberCursorState(
                member_id=mid,
                display_name=display_name,
                color=color,
                file_rel_path=active_file,
                line=line,
                col=col,
                sel_start=sel_start,
                sel_end=sel_end,
                is_editing=is_editing,
                updated_at=time.time(),
            )

        get_bus().publish(
            "team.presence.updated",
            {"member_id": mid, "file": active_file},
            source="presence.tracker",
        )

    # ── Local Editor Hooks ───────────────────────────────────────────────
    def notify_file_opened(self, file_path: str | Path) -> None:
        rel = to_workspace_rel_path(file_path)
        with self._lock:
            self._local_opened.add(rel)
            self._local_active_file = rel
        self._broadcast_local_state(line=1, col=1, sel_start=0, sel_end=0, is_editing=False)

    def notify_file_closed(self, file_path: str | Path) -> None:
        rel = to_workspace_rel_path(file_path)
        with self._lock:
            self._local_opened.discard(rel)
            if self._local_active_file == rel:
                self._local_active_file = next(iter(self._local_opened), "")
            if self._local_editing_file == rel:
                self._local_editing_file = ""
        self._broadcast_local_state(line=1, col=1, sel_start=0, sel_end=0, is_editing=False)

    def notify_cursor_and_activity(
        self,
        file_path: str | Path,
        *,
        line: int,
        col: int,
        sel_start: int = 0,
        sel_end: int = 0,
        is_editing: bool = False,
    ) -> None:
        rel = to_workspace_rel_path(file_path)
        with self._lock:
            self._local_opened.add(rel)
            self._local_active_file = rel
            self._local_editing_file = rel if is_editing else ""
        self._broadcast_local_state(
            line=line,
            col=col,
            sel_start=sel_start,
            sel_end=sel_end,
            is_editing=is_editing,
        )

    def _broadcast_local_state(
        self,
        *,
        line: int,
        col: int,
        sel_start: int,
        sel_end: int,
        is_editing: bool,
    ) -> None:
        if not self._manager.state.is_active:
            return
        mid = self._manager.state.local_member_id
        prof = self._manager.state.get_member(mid)
        if not prof:
            return

        with self._lock:
            opened = sorted(self._local_opened)
            active = self._local_active_file

        updated_prof = TeamMemberProfile.from_dict({
            **prof.to_dict(),
            "activity_status": "editing" if is_editing else ("viewing" if active else "idle"),
            "current_file": active,
            "opened_files": opened,
        })
        self._manager.state.upsert_member(updated_prof)

        env = create_message(
            MessageType.PRESENCE_UPDATE,
            mid,
            {
                "display_name": prof.display_name,
                "color": prof.color,
                "active_file": active,
                "opened_files": opened,
                "is_editing": is_editing,
                "line": line,
                "col": col,
                "sel_start": sel_start,
                "sel_end": sel_end,
            },
        )
        self._manager.send_message(env)
        get_bus().publish("team.presence.updated", {"member_id": mid, "file": active}, source="presence.tracker")

    # ── Queries for UI Widgets ───────────────────────────────────────────
    def indicators_for_file(self, file_path: str | Path) -> list[FilePresenceIndicator]:
        rel = to_workspace_rel_path(file_path)
        results: list[FilePresenceIndicator] = []
        for m in self._manager.state.members():
            if not m.online:
                continue
            opened_set = set(m.opened_files)
            if m.current_file:
                opened_set.add(m.current_file)
            if rel in opened_set:
                editing_here = (m.activity_status == "editing" and m.current_file == rel)
                results.append(
                    FilePresenceIndicator(
                        member_id=m.member_id,
                        display_name=m.display_name,
                        color=m.color or "#8aadf4",
                        is_editing=editing_here,
                    )
                )
        return results

    def remote_cursors_for_file(self, file_path: str | Path) -> list[MemberCursorState]:
        rel = to_workspace_rel_path(file_path)
        local_id = self._manager.state.local_member_id
        with self._lock:
            return [
                cur for mid, cur in self._cursors.items()
                if mid != local_id and cur.file_rel_path == rel
            ]

    def get_member_cursor(self, member_id: str) -> Optional[MemberCursorState]:
        with self._lock:
            return self._cursors.get(member_id)


_tracker: Optional[PresenceTracker] = None


def get_presence_tracker() -> PresenceTracker:
    global _tracker
    if _tracker is None:
        _tracker = PresenceTracker()
    return _tracker
