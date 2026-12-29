"""
Host / Join Team Session Dialog for DevRoom Team.
Features:
- Host tab: session name, adapter/IP selector (read-only system inspection), port,
  optional session password, user-selectable personal color, invitation code generator,
  and live connected members list.
- Join tab: LAN UDP host scanner, direct IP:Port entry, connection test, password or
  invitation code authentication, and personal color selector.
- Opens Windows Network Settings on explicit user action without modifying OS IP settings.
"""
from __future__ import annotations

import os
import socket
import subprocess
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from team.client import TeamClientError
from team.discovery import DiscoveredHost, list_local_adapters
from team.manager import TeamManager, get_team_manager
from team.session import TeamConnectionMode
from ui.common.icons import make_icon, set_icon, set_label_icon, set_tab_icon
from ui.team.lobby_panel import LobbyPanel


_ORPHAN_THREADS: list[QThread] = []


def _retire_thread(worker: QThread) -> None:
    """Detach and delete a worker only after it has really stopped."""
    try:
        worker.setParent(None)
    except RuntimeError:
        return
    _ORPHAN_THREADS.append(worker)

    def _cleanup() -> None:
        try:
            _ORPHAN_THREADS.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    worker.finished.connect(_cleanup)
    if worker.isFinished():
        _cleanup()


def _stop_thread(worker: Optional[QThread], timeout_ms: int = 0) -> None:
    """Wait briefly for a worker then retire it safely if still running."""
    if worker is None:
        return
    try:
        if worker.isRunning():
            if timeout_ms > 0:
                worker.wait(timeout_ms)
            if worker.isRunning():
                _retire_thread(worker)
                return
        worker.deleteLater()
    except RuntimeError:
        pass


class _LanScanWorker(QThread):
    """Scans the LAN for active DevRoom Team hosts in a background thread."""

    scan_done = Signal(list)

    def __init__(self, manager: TeamManager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager

    def run(self) -> None:
        hosts = self._manager.discover_lan_hosts(timeout_sec=1.5)
        self.scan_done.emit(hosts)


class _ConnectionTestWorker(QThread):
    """Tests TCP reachability of a target IP:Port without blocking UI."""

    result_ready = Signal(bool, str)

    def __init__(self, ip: str, port: int, parent=None) -> None:
        super().__init__(parent)
        self._ip = ip
        self._port = port

    def run(self) -> None:
        try:
            with socket.create_connection((self._ip, self._port), timeout=2.5):
                self.result_ready.emit(True, f"Port {self._port} on {self._ip} is reachable.")
        except OSError as exc:
            self.result_ready.emit(False, f"Connection failed: {exc}")


class _JoinWorker(QThread):
    """Runs the blocking join/approval handshake off the Qt UI thread."""

    waiting = Signal(str)
    joined = Signal(object)
    failed = Signal(str)

    def __init__(self, manager: TeamManager, join_kwargs: dict, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._join_kwargs = join_kwargs

    def run(self) -> None:
        try:
            sess = self._manager.join_session(
                **self._join_kwargs,
                on_approval_pending=lambda request_id: self.waiting.emit(request_id),
            )
            self.joined.emit(sess)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class HostJoinDialog(QDialog):
    """Modal dialog for hosting or joining a LAN DevRoom Team session."""

    session_changed = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        initial_tab: int = 0,
        manager: Optional[TeamManager] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager or get_team_manager()
        self._scan_worker: Optional[_LanScanWorker] = None
        self._test_worker: Optional[_ConnectionTestWorker] = None
        self._join_worker: Optional[_JoinWorker] = None
        self._host_color: str = ""
        self._join_color: str = ""
        self._closed = False

        self.setWindowTitle("DevRoom Team — Host / Join LAN Session")
        self.setMinimumSize(700, 620)
        self._build_ui()
        self.tabs.setCurrentIndex(max(0, min(1, initial_tab)))
        self._refresh_adapters()
        self._refresh_session_status()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # Top active session status banner
        status_box = QGroupBox("Current LAN Session Status")
        sb_layout = QHBoxLayout(status_box)
        self.status_lbl = QLabel("Offline (Single-User Mode)")
        self.status_lbl.setStyleSheet("font-weight: bold; color: #cad3f5;")
        sb_layout.addWidget(self.status_lbl, stretch=1)

        self.disconnect_btn = QPushButton("Disconnect / Stop Session")
        self.disconnect_btn.setObjectName("danger")
        set_icon(self.disconnect_btn, "power", "on-accent", 14)
        self.disconnect_btn.clicked.connect(self._on_disconnect)
        sb_layout.addWidget(self.disconnect_btn)
        layout.addWidget(status_box)

        # Host & Join tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_host_tab(), "Host a Team Session")
        self.tabs.addTab(self._build_join_tab(), "Join a Team Session")
        set_tab_icon(self.tabs, 0, "server", "success", 16)
        set_tab_icon(self.tabs, 1, "log-in", "accent", 16)
        layout.addWidget(self.tabs, stretch=1)

        # Bottom close button
        bottom = QHBoxLayout()
        win_net_btn = QPushButton("Windows Network Settings…")
        set_icon(win_net_btn, "globe", "accent", 14)
        win_net_btn.setToolTip("Open Windows network adapter settings without altering system IP automatically")
        win_net_btn.clicked.connect(self._open_windows_network_settings)
        bottom.addWidget(win_net_btn)
        bottom.addStretch()

        close_btn = QPushButton("Close")
        set_icon(close_btn, "x", None, 14)
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

    def _build_host_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        form = QFormLayout()

        self.host_session_name = QLineEdit("DevRoom Team Session")
        form.addRow("Session Name:", self.host_session_name)

        self.host_display_name = QLineEdit(socket.gethostname())
        form.addRow("Your Display Name:", self.host_display_name)

        adapter_row = QHBoxLayout()
        self.adapter_combo = QComboBox()
        adapter_row.addWidget(self.adapter_combo, stretch=1)
        refresh_net_btn = QPushButton("")
        set_icon(refresh_net_btn, "refresh", None, 13)
        refresh_net_btn.setFixedWidth(34)
        refresh_net_btn.setToolTip("Refresh local network adapters")
        refresh_net_btn.clicked.connect(self._refresh_adapters)
        adapter_row.addWidget(refresh_net_btn)
        form.addRow("Network Adapter / Bind IP:", adapter_row)

        self.host_port = QSpinBox()
        self.host_port.setRange(1024, 65535)
        self.host_port.setValue(45821)
        form.addRow("TCP Port:", self.host_port)

        self.host_password = QLineEdit()
        self.host_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.host_password.setPlaceholderText("Optional session password")
        form.addRow("Session Password:", self.host_password)

        color_row = QHBoxLayout()
        self.host_color_btn = QPushButton("Choose Personal Color…")
        set_icon(self.host_color_btn, "palette", "pink", 14)
        self.host_color_btn.clicked.connect(lambda: self._pick_color(is_host=True))
        color_row.addWidget(self.host_color_btn)
        self.host_color_preview = QLabel("No color selected")
        self.host_color_preview.setStyleSheet("color: #a5adcb;")
        color_row.addWidget(self.host_color_preview, stretch=1)
        form.addRow("Personal Color:", color_row)

        self.beacon_check = QCheckBox("Broadcast session on LAN (UDP discovery)")
        self.beacon_check.setChecked(True)
        form.addRow(self.beacon_check)

        self.require_approval_check = QCheckBox(
            "Enable Waiting Room (host must approve each join request)"
        )
        self.require_approval_check.setChecked(True)
        self.require_approval_check.setToolTip(
            "New guests wait in the lobby until you approve or deny them. "
            "You can change this live while hosting."
        )
        set_icon(self.require_approval_check, "user-clock", "warn", 14)
        self.require_approval_check.toggled.connect(self._on_require_approval_toggled)
        form.addRow(self.require_approval_check)

        layout.addLayout(form)

        # Action & invite row
        act_row = QHBoxLayout()
        self.start_host_btn = QPushButton("Start Hosting Session")
        self.start_host_btn.setObjectName("primary")
        set_icon(self.start_host_btn, "play", "on-accent", 14)
        self.start_host_btn.clicked.connect(self._on_start_hosting)
        act_row.addWidget(self.start_host_btn)

        self.gen_invite_btn = QPushButton("Generate Invitation Code")
        set_icon(self.gen_invite_btn, "key", "warn", 14)
        self.gen_invite_btn.clicked.connect(self._on_generate_invite)
        act_row.addWidget(self.gen_invite_btn)
        layout.addLayout(act_row)

        invite_row = QHBoxLayout()
        invite_row.addWidget(QLabel("Active Invite Code:"))
        self.invite_display = QLineEdit()
        self.invite_display.setReadOnly(True)
        self.invite_display.setPlaceholderText("Click 'Generate Invitation Code' while hosting")
        invite_row.addWidget(self.invite_display, stretch=1)
        layout.addLayout(invite_row)

        layout.addWidget(QLabel("Connected Session Members:"))
        self.host_members_list = QListWidget()
        self.host_members_list.setMaximumHeight(100)
        layout.addWidget(self.host_members_list)

        self.lobby_panel = LobbyPanel(w, manager=self._manager, show_hint=True)
        layout.addWidget(self.lobby_panel)

        return w

    def _build_join_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        scan_row = QHBoxLayout()
        scan_row.addWidget(QLabel("Discovered LAN Sessions:"))
        scan_row.addStretch()
        self.scan_btn = QPushButton("Scan LAN")
        set_icon(self.scan_btn, "scan", "accent", 14)
        self.scan_btn.clicked.connect(self._on_scan_lan)
        scan_row.addWidget(self.scan_btn)
        layout.addLayout(scan_row)

        self.discovered_list = QListWidget()
        self.discovered_list.setMaximumHeight(110)
        self.discovered_list.itemClicked.connect(self._on_discovered_clicked)
        layout.addWidget(self.discovered_list)

        form = QFormLayout()

        self.join_ip = QLineEdit()
        self.join_ip.setPlaceholderText("e.g. 192.168.1.15")
        form.addRow("Host IP Address:", self.join_ip)

        self.join_port = QSpinBox()
        self.join_port.setRange(1024, 65535)
        self.join_port.setValue(45821)
        form.addRow("Host Port:", self.join_port)

        self.join_display_name = QLineEdit(socket.gethostname())
        form.addRow("Your Display Name:", self.join_display_name)

        self.join_password = QLineEdit()
        self.join_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.join_password.setPlaceholderText("Required if host set a password")
        form.addRow("Session Password:", self.join_password)

        self.join_invite = QLineEdit()
        self.join_invite.setPlaceholderText("Optional invitation code (e.g. A1B2-C3D4)")
        form.addRow("Invitation Code:", self.join_invite)

        color_row = QHBoxLayout()
        self.join_color_btn = QPushButton("Choose Personal Color…")
        set_icon(self.join_color_btn, "palette", "pink", 14)
        self.join_color_btn.clicked.connect(lambda: self._pick_color(is_host=False))
        color_row.addWidget(self.join_color_btn)
        self.join_color_preview = QLabel("No color selected")
        self.join_color_preview.setStyleSheet("color: #a5adcb;")
        color_row.addWidget(self.join_color_preview, stretch=1)
        form.addRow("Personal Color:", color_row)

        self.auto_reconnect_check = QCheckBox("Auto-reconnect if LAN connection drops")
        self.auto_reconnect_check.setChecked(True)
        form.addRow(self.auto_reconnect_check)

        layout.addLayout(form)

        btn_row = QHBoxLayout()
        self.test_conn_btn = QPushButton("Test Connection")
        set_icon(self.test_conn_btn, "pulse", "warn", 14)
        self.test_conn_btn.clicked.connect(self._on_test_connection)
        btn_row.addWidget(self.test_conn_btn)

        self.join_btn = QPushButton("Join Session")
        self.join_btn.setObjectName("primary")
        set_icon(self.join_btn, "log-in", "on-accent", 14)
        self.join_btn.clicked.connect(self._on_join_session)
        btn_row.addWidget(self.join_btn, stretch=1)
        layout.addLayout(btn_row)

        self.join_status_frame = QFrame()
        self.join_status_frame.setStyleSheet(
            "QFrame { background-color: #181926; border: 1px solid #494d64; border-radius: 6px; }"
        )
        status_layout = QHBoxLayout(self.join_status_frame)
        status_layout.setContentsMargins(8, 5, 8, 5)
        status_layout.setSpacing(6)
        self._join_status_icon = QLabel()
        set_label_icon(self._join_status_icon, "clock", "warn", 14)
        status_layout.addWidget(self._join_status_icon)
        self.join_status_lbl = QLabel("")
        self.join_status_lbl.setStyleSheet("color: #eed49f; font-size: 11px; border: none;")
        self.join_status_lbl.setWordWrap(True)
        status_layout.addWidget(self.join_status_lbl, stretch=1)
        self.join_status_frame.hide()
        layout.addWidget(self.join_status_frame)

        return w

    def _refresh_adapters(self) -> None:
        self.adapter_combo.clear()
        self.adapter_combo.addItem("All Interfaces (0.0.0.0)", "0.0.0.0")
        for adapter in self._manager.get_network_adapters():
            self.adapter_combo.addItem(f"{adapter.name} — {adapter.ip}", adapter.ip)

    def _pick_color(self, *, is_host: bool) -> None:
        chosen = QColorDialog.getColor(QColor("#8aadf4"), self, "Select Your Personal Team Color")
        if not chosen.isValid():
            return
        hex_color = chosen.name()
        if is_host:
            self._host_color = hex_color
            self.host_color_preview.setText(f"● {hex_color}")
            self.host_color_preview.setStyleSheet(f"color: {hex_color}; font-weight: bold;")
        else:
            self._join_color = hex_color
            self.join_color_preview.setText(f"● {hex_color}")
            self.join_color_preview.setStyleSheet(f"color: {hex_color}; font-weight: bold;")

    def _refresh_session_status(self) -> None:
        mode = self._manager.state.mode
        sess = self._manager.state.session
        self.host_members_list.clear()

        self.require_approval_check.blockSignals(True)
        if mode == TeamConnectionMode.HOSTING and sess:
            self.status_lbl.setText(
                f"Hosting '{sess.session_name}' on {sess.bind_ip}:{sess.port}"
            )
            self.status_lbl.setStyleSheet("font-weight: bold; color: #a6da95;")
            self.disconnect_btn.setEnabled(True)
            self.gen_invite_btn.setEnabled(True)
            self.require_approval_check.setEnabled(True)
            self.require_approval_check.setChecked(self._manager.require_approval)
        elif mode == TeamConnectionMode.CLIENT and sess:
            self.status_lbl.setText(
                f"Connected to '{sess.session_name}' ({sess.bind_ip}:{sess.port})"
            )
            self.status_lbl.setStyleSheet("font-weight: bold; color: #8aadf4;")
            self.disconnect_btn.setEnabled(True)
            self.gen_invite_btn.setEnabled(False)
            self.require_approval_check.setEnabled(False)
        else:
            if self._is_joining():
                self.status_lbl.setText("Connecting to a LAN Team session…")
                self.status_lbl.setStyleSheet("font-weight: bold; color: #eed49f;")
                self.disconnect_btn.setEnabled(True)
            else:
                self.status_lbl.setText("Offline (Single-User Mode)")
                self.status_lbl.setStyleSheet("font-weight: bold; color: #a5adcb;")
                self.disconnect_btn.setEnabled(False)
            self.gen_invite_btn.setEnabled(False)
            self.require_approval_check.setEnabled(True)
        if mode != TeamConnectionMode.HOSTING:
            # An invite code belongs to one hosting session; clear it once the
            # session is stopped/ended so stale codes are not shown as active.
            self.invite_display.clear()
        self.require_approval_check.blockSignals(False)

        for m in self._manager.state.members():
            badge = f"[{m.role.value.upper()}]"
            color_txt = f" ({m.color})" if m.color else ""
            muted_txt = " · Muted" if m.muted else ""
            item = QListWidgetItem(f"● {m.display_name} {badge}{muted_txt}{color_txt}")
            if m.color:
                item.setForeground(QColor(m.color))
            self.host_members_list.addItem(item)
        self.lobby_panel.refresh()

    def _is_joining(self) -> bool:
        return bool(self._join_worker and self._join_worker.isRunning())

    def _on_require_approval_toggled(self, checked: bool) -> None:
        if self._manager.state.mode != TeamConnectionMode.HOSTING:
            return
        if not self._manager.set_require_approval(bool(checked)):
            # Revert if the policy could not be changed.
            self._refresh_session_status()

    def _on_start_hosting(self) -> None:
        bind_ip = str(self.adapter_combo.currentData() or "0.0.0.0")
        self.invite_display.clear()
        try:
            sess = self._manager.start_hosting(
                session_name=self.host_session_name.text(),
                display_name=self.host_display_name.text(),
                bind_ip=bind_ip,
                port=self.host_port.value(),
                password=self.host_password.text(),
                member_color=self._host_color,
                enable_beacon=self.beacon_check.isChecked(),
                require_approval=self.require_approval_check.isChecked(),
            )
            self._refresh_session_status()
            self.session_changed.emit()
            QMessageBox.information(
                self,
                "Team Session Started",
                f"Session '{sess.session_name}' is live on port {sess.port}.",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Hosting Failed", str(exc))

    def _on_generate_invite(self) -> None:
        ticket = self._manager.create_invitation(ttl_seconds=3600)
        if not ticket:
            QMessageBox.warning(self, "Not Hosting", "Start hosting a session first.")
            return
        self.invite_display.setText(ticket.code)

    def _on_scan_lan(self) -> None:
        if self._scan_worker and self._scan_worker.isRunning():
            return
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("Scanning…")
        self.discovered_list.clear()

        self._scan_worker = _LanScanWorker(self._manager, parent=self)
        self._scan_worker.scan_done.connect(self._on_scan_done)
        self._scan_worker.start()

    def _on_scan_done(self, hosts: list[DiscoveredHost]) -> None:
        if self._closed:
            return
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("Scan LAN")
        if not hosts:
            item = QListWidgetItem("No active LAN sessions discovered automatically. Enter Host IP manually.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.discovered_list.addItem(item)
            return

        for h in hosts:
            lock = "Locked" if h.requires_password else "Open"
            item = QListWidgetItem(
                f"{h.session_name} — Host: {h.host_name} ({h.ip}:{h.port}) · {h.member_count} member(s) · {lock}"
            )
            item.setIcon(make_icon("lock" if h.requires_password else "unlock", "warn" if h.requires_password else "success", 14))
            item.setData(Qt.ItemDataRole.UserRole, (h.ip, h.port))
            self.discovered_list.addItem(item)

    def _on_discovered_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self.join_ip.setText(str(data[0]))
            self.join_port.setValue(int(data[1]))

    def _on_test_connection(self) -> None:
        ip = self.join_ip.text().strip()
        if not ip:
            QMessageBox.warning(self, "Missing IP", "Enter a Host IP address first.")
            return
        if self._test_worker and self._test_worker.isRunning():
            return
        self.test_conn_btn.setEnabled(False)
        self._test_worker = _ConnectionTestWorker(ip, self.join_port.value(), parent=self)
        self._test_worker.result_ready.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_finished(self, ok: bool, msg: str) -> None:
        if self._closed:
            return
        self.test_conn_btn.setEnabled(True)
        if ok:
            QMessageBox.information(self, "Connection Test Passed", msg)
        else:
            QMessageBox.warning(self, "Connection Test Failed", msg)

    def _set_join_status(self, text: str, icon: str = "clock", color: str = "warn") -> None:
        if not text:
            self.join_status_frame.hide()
            return
        set_label_icon(self._join_status_icon, icon, color, 14)
        self.join_status_lbl.setText(text)
        self.join_status_frame.show()

    def _on_join_session(self) -> None:
        if self._is_joining():
            return
        ip = self.join_ip.text().strip()
        if not ip:
            QMessageBox.warning(self, "Missing IP", "Enter the Host IP address.")
            return

        join_kwargs = {
            "host_ip": ip,
            "port": self.join_port.value(),
            "display_name": self.join_display_name.text(),
            "password": self.join_password.text(),
            "invite_code": self.join_invite.text(),
            "member_color": self._join_color,
            "auto_reconnect": self.auto_reconnect_check.isChecked(),
        }
        self.join_btn.setEnabled(False)
        self.test_conn_btn.setEnabled(False)
        self.join_btn.setText("Joining…")
        self._set_join_status(f"Connecting to {ip}:{self.join_port.value()}…", "network", "accent")
        self.status_lbl.setText("Connecting to a LAN Team session…")
        self.status_lbl.setStyleSheet("font-weight: bold; color: #eed49f;")
        self.disconnect_btn.setEnabled(True)

        self._join_worker = _JoinWorker(self._manager, join_kwargs, parent=self)
        self._join_worker.waiting.connect(self._on_join_waiting)
        self._join_worker.joined.connect(self._on_join_joined)
        self._join_worker.failed.connect(self._on_join_failed)
        self._join_worker.start()

    def _on_join_waiting(self, _request_id: str) -> None:
        if self._join_worker is None:
            return
        # (guard above ignores stale queued signals after a cancelled join)
        self.join_btn.setText("Waiting for Approval…")
        self._set_join_status(
            "Waiting for host approval — the host has been notified in the Waiting Room.",
            "user-clock",
            "warn",
        )
        self.status_lbl.setText("Waiting for host approval…")
        self.session_changed.emit()

    def _reset_join_controls(self) -> None:
        self.join_btn.setEnabled(True)
        self.test_conn_btn.setEnabled(True)
        self.join_btn.setText("Join Session")
        self._set_join_status("")

    def _finish_join_worker(self) -> None:
        worker = self._join_worker
        self._join_worker = None
        if worker is not None:
            try:
                worker.wait(500)
            except RuntimeError:
                worker = None
            if worker is not None and worker.isRunning():
                _retire_thread(worker)
            elif worker is not None:
                worker.deleteLater()
        self._reset_join_controls()

    def _on_join_joined(self, sess) -> None:
        if self._join_worker is None:
            return
        self._finish_join_worker()
        self._refresh_session_status()
        self.session_changed.emit()
        QMessageBox.information(
            self,
            "Connected to Team Session",
            f"Joined '{sess.session_name}' successfully.",
        )

    def _on_join_failed(self, message: str) -> None:
        if self._join_worker is None:
            return
        self._finish_join_worker()
        self._refresh_session_status()
        self.session_changed.emit()
        self.tabs.setCurrentIndex(1)
        self._set_join_status(message, "alert-circle", "danger")
        QMessageBox.critical(self, "Join Failed", message)

    def _cancel_pending_join(self) -> None:
        worker = self._join_worker
        if worker is None:
            return
        self._join_worker = None
        if worker.isRunning():
            try:
                self._manager.shutdown_session()
            except Exception:  # noqa: BLE001
                pass
            try:
                worker.wait(6500)
            except RuntimeError:
                pass
        if worker.isRunning():
            _retire_thread(worker)
        else:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
        self._reset_join_controls()

    def _shutdown_workers(self) -> None:
        self._closed = True
        self._cancel_pending_join()
        for attr in ("_scan_worker", "_test_worker"):
            worker = getattr(self, attr, None)
            setattr(self, attr, None)
            if worker is not None:
                for sig_name in ("scan_done", "result_ready"):
                    sig = getattr(worker, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except (RuntimeError, TypeError):
                            pass
                _stop_thread(worker, 4000)
        lobby = getattr(self, "lobby_panel", None)
        if lobby is not None:
            try:
                lobby.detach()
            except Exception:  # noqa: BLE001
                pass

    def _on_disconnect(self) -> None:
        self._cancel_pending_join()
        self._manager.shutdown_session()
        self.invite_display.clear()
        self._set_join_status("")
        self._refresh_session_status()
        self.session_changed.emit()

    def accept(self) -> None:  # noqa: D401 - Qt override
        self._shutdown_workers()
        super().accept()

    def reject(self) -> None:  # noqa: D401 - Qt override
        self._shutdown_workers()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._shutdown_workers()
        super().closeEvent(event)

    def _open_windows_network_settings(self) -> None:
        if os.name == "nt":
            try:
                os.startfile("ms-settings:network-status")  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                subprocess.Popen(["control", "ncpa.cpl"])
        else:
            QMessageBox.information(
                self,
                "Network Settings",
                "Please open your operating system's network adapter settings.",
            )
