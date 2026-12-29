"""
Waiting Room / Lobby UI for DevRoom Team.

Displays pending join requests (name, address, color) and lets the host approve
(with a live role choice) or deny each request.  All state comes from
``TeamManager.lobby_requests()`` and is refreshed through the EventBus on the
Qt main thread.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.events import Event, get_bus
from team.manager import TeamManager, get_team_manager
from team.permissions import Role
from team.session import TeamConnectionMode
from ui.common.icons import set_combo_icon, set_icon, set_label_icon

# Roles the host can assign while approving a join request.  Ownership can
# never be granted to joining members.
APPROVAL_ROLE_CHOICES: tuple[tuple[Role, str, str], ...] = (
    (Role.DEVELOPER, "Developer", "code"),
    (Role.REVIEWER, "Reviewer", "eye"),
    (Role.VIEWER, "Viewer", "user"),
    (Role.ADMIN, "Admin", "shield"),
)


class LobbyPanel(QWidget):
    """Waiting Room list with approve/deny controls for pending joins."""

    count_changed = Signal(int)
    request_handled = Signal()

    _bus_refresh_signal = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        manager: Optional[TeamManager] = None,
        show_hint: bool = True,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self._role_selection: dict[str, Role] = {}
        self._rows_widget: Optional[QWidget] = None
        self._rows_layout: Optional[QVBoxLayout] = None
        self._show_hint = show_hint
        self._detached = False

        self._build_ui()
        self._bus_refresh_signal.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        self._topics = (
            "team.lobby.updated",
            "team.state_changed",
            "team.member.joined",
            "team.member.left",
            "team.member.banned",
        )
        for topic in self._topics:
            get_bus().subscribe(topic, self._on_bus_event)
        self.refresh()

    def detach(self) -> None:
        """Unsubscribe from global team events (prevents leaks when closed)."""
        if self._detached:
            return
        self._detached = True
        try:
            bus = get_bus()
            for topic in self._topics:
                bus.unsubscribe(topic, self._on_bus_event)
        except Exception:  # noqa: BLE001
            pass

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self._icon_lbl = QLabel()
        set_label_icon(self._icon_lbl, "user-clock", "warn", 16)
        header.addWidget(self._icon_lbl)

        title = QLabel("Waiting Room")
        title.setStyleSheet("font-weight: bold; font-size: 12px; color: #cad3f5;")
        header.addWidget(title)

        self.count_lbl = QLabel("0 pending")
        self.count_lbl.setStyleSheet(
            "color: #eed49f; font-size: 11px; font-weight: bold; "
            "background-color: #2a2b3d; border: 1px solid #494d64; "
            "border-radius: 8px; padding: 1px 7px;"
        )
        header.addWidget(self.count_lbl)
        header.addStretch()

        if self._show_hint:
            hint = QLabel("Approve or deny people asking to join your session.")
            hint.setStyleSheet("color: #8b93b0; font-size: 11px;")
            header.addWidget(hint)
        layout.addLayout(header)

        self.container = QFrame()
        self.container.setStyleSheet(
            "QFrame#lobbyContainer { background-color: #181926; "
            "border: 1px solid #363a4f; border-radius: 6px; }"
        )
        self.container.setObjectName("lobbyContainer")
        container_layout = QVBoxLayout(self.container)
        container_layout.setContentsMargins(8, 8, 8, 8)
        container_layout.setSpacing(6)
        layout.addWidget(self.container)

        self.empty_row = QWidget()
        empty_layout = QHBoxLayout(self.empty_row)
        empty_layout.setContentsMargins(2, 4, 2, 4)
        empty_layout.setSpacing(6)
        self._empty_icon = QLabel()
        set_label_icon(self._empty_icon, "clock", "muted", 14)
        empty_layout.addWidget(self._empty_icon)
        self.empty_lbl = QLabel("No pending join requests.")
        self.empty_lbl.setStyleSheet("color: #a5adcb; font-size: 11px;")
        empty_layout.addWidget(self.empty_lbl, stretch=1)
        container_layout.addWidget(self.empty_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setMaximumHeight(190)
        self.scroll.setMinimumHeight(64)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._rows_widget = QWidget()
        self._rows_widget.setStyleSheet("background: transparent;")
        self._rows_layout = QVBoxLayout(self._rows_widget)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(6)
        self._rows_layout.addStretch(1)
        self.scroll.setWidget(self._rows_widget)
        container_layout.addWidget(self.scroll)
        self.scroll.setVisible(False)

    # ── Refresh / events ─────────────────────────────────────────────────
    def _on_bus_event(self, _event: Event) -> None:
        self._bus_refresh_signal.emit()

    def _clear_rows(self) -> None:
        if self._rows_layout is None:
            return
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def refresh(self) -> None:
        hosting = (
            self._manager.state.mode == TeamConnectionMode.HOSTING
            and self._manager.state.is_active
        )
        requests = self._manager.lobby_requests() if hosting else []

        active_ids = {str(req.get("request_id") or "") for req in requests}
        for rid in list(self._role_selection.keys()):
            if rid not in active_ids:
                self._role_selection.pop(rid, None)

        self.count_lbl.setText(
            f"{len(requests)} pending" if len(requests) != 1 else "1 pending"
        )
        self.count_changed.emit(len(requests))

        self._clear_rows()
        self.empty_row.setVisible(not requests)
        self.scroll.setVisible(bool(requests))
        if not hosting:
            self.empty_lbl.setText(
                "Start hosting a Team session to use the Waiting Room."
            )
        elif not requests:
            self.empty_lbl.setText("No pending join requests.")
        else:
            self.empty_lbl.setText("No pending join requests.")
            self._populate(requests)
        if self._rows_layout is not None:
            self._rows_layout.addStretch(1)

    def _populate(self, requests: list[dict]) -> None:
        assert self._rows_layout is not None
        for req in requests:
            self._rows_layout.addWidget(self._build_row(req))

    def _build_row(self, req: dict) -> QWidget:
        request_id = str(req.get("request_id") or "")
        color = str(req.get("color") or "")
        display_name = str(req.get("display_name") or "Guest")
        address = str(req.get("address") or req.get("ip") or "unknown address")

        row = QFrame()
        row.setStyleSheet(
            "QFrame#lobbyRequestRow { background-color: #1e2030; "
            "border: 1px solid #363a4f; border-radius: 6px; }"
        )
        row.setObjectName("lobbyRequestRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 6, 8, 6)
        row_layout.setSpacing(8)

        avatar = QLabel()
        set_label_icon(avatar, "user", color or "accent", 18)
        row_layout.addWidget(avatar)

        info_col = QVBoxLayout()
        info_col.setSpacing(1)
        name_lbl = QLabel(display_name)
        name_lbl.setStyleSheet("color: #cad3f5; font-weight: bold; font-size: 12px;")
        info_col.addWidget(name_lbl)
        addr_lbl = QLabel(address)
        addr_lbl.setStyleSheet("color: #8b93b0; font-size: 10px;")
        info_col.addWidget(addr_lbl)
        row_layout.addLayout(info_col, stretch=1)

        if color:
            swatch = QLabel()
            swatch.setFixedSize(12, 12)
            swatch.setStyleSheet(
                f"background-color: {QColor(color).name()}; "
                "border: 1px solid #494d64; border-radius: 6px;"
            )
            swatch.setToolTip(f"Requested personal color: {color}")
            row_layout.addWidget(swatch)

        role_combo = QComboBox()
        role_combo.setToolTip("Role to assign when this member is approved")
        selected_role = self._role_selection.get(request_id, Role.DEVELOPER)
        for idx, (role, label, icon_name) in enumerate(APPROVAL_ROLE_CHOICES):
            role_combo.addItem(label, role.value)
            set_combo_icon(role_combo, idx, icon_name, "accent", 13)
        role_idx = role_combo.findData(selected_role.value)
        if role_idx >= 0:
            role_combo.setCurrentIndex(role_idx)
        role_combo.currentIndexChanged.connect(
            lambda _i, rid=request_id, combo=role_combo: self._remember_role(rid, combo)
        )
        row_layout.addWidget(role_combo)

        approve_btn = QPushButton("Approve")
        approve_btn.setObjectName("primary")
        set_icon(approve_btn, "user-check", "on-accent", 13)
        approve_btn.setToolTip(
            f"Approve {display_name} and admit them with the selected role"
        )
        approve_btn.clicked.connect(
            lambda _checked=False, rid=request_id, combo=role_combo: self._approve(rid, combo)
        )
        row_layout.addWidget(approve_btn)

        deny_btn = QPushButton("Deny")
        deny_btn.setObjectName("danger")
        set_icon(deny_btn, "user-x", "on-accent", 13)
        deny_btn.setToolTip(f"Deny {display_name}'s join request")
        deny_btn.clicked.connect(lambda _checked=False, rid=request_id: self._deny(rid))
        row_layout.addWidget(deny_btn)

        return row

    def _remember_role(self, request_id: str, combo: QComboBox) -> None:
        raw = str(combo.currentData() or Role.DEVELOPER.value)
        try:
            self._role_selection[request_id] = Role(raw)
        except ValueError:
            self._role_selection[request_id] = Role.DEVELOPER

    def _approve(self, request_id: str, combo: QComboBox) -> None:
        self._remember_role(request_id, combo)
        role = self._role_selection.get(request_id, Role.DEVELOPER)
        if not self._manager.approve_join_request(request_id, role):
            QMessageBox.warning(
                self,
                "Request Unavailable",
                "That join request is no longer pending. It may have expired, been "
                "cancelled by the guest, or already been handled.",
            )
        self.request_handled.emit()
        self.refresh()

    def _deny(self, request_id: str) -> None:
        if not self._manager.deny_join_request(request_id, "Host declined the join request."):
            QMessageBox.warning(
                self,
                "Request Unavailable",
                "That join request is no longer pending.",
            )
        self.request_handled.emit()
        self.refresh()


class LobbyDialog(QDialog):
    """Standalone Waiting Room dialog used from the Team Members panel."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        manager: Optional[TeamManager] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self.setWindowTitle("Waiting Room — Join Requests")
        self.setMinimumSize(600, 380)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.panel = LobbyPanel(self, manager=self._manager, show_hint=True)
        self.panel.count_changed.connect(self._on_count_changed)
        layout.addWidget(self.panel, stretch=1)

        bottom = QHBoxLayout()
        policy_btn = QPushButton("Toggle Waiting Room")
        set_icon(policy_btn, "shield", "accent", 13)
        policy_btn.setToolTip(
            "Turn the Waiting Room on/off. Turning it off approves everyone waiting."
        )
        policy_btn.clicked.connect(self._on_toggle_policy)
        bottom.addWidget(policy_btn)
        bottom.addStretch()

        close_btn = QPushButton("Close")
        set_icon(close_btn, "x", None, 13)
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)
        self._on_count_changed(len(self._manager.lobby_requests()))

    def _on_count_changed(self, count: int) -> None:
        suffix = "1 pending request" if count == 1 else f"{count} pending requests"
        self.setWindowTitle(f"Waiting Room — {suffix}")

    def _on_toggle_policy(self) -> None:
        enabled = not self._manager.require_approval
        self._manager.set_require_approval(enabled)
        self.panel.refresh()

    def _detach(self) -> None:
        panel = getattr(self, "panel", None)
        if panel is not None:
            panel.detach()

    def accept(self) -> None:  # noqa: D401 - Qt override
        self._detach()
        super().accept()

    def reject(self) -> None:  # noqa: D401 - Qt override
        self._detach()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._detach()
        super().closeEvent(event)
