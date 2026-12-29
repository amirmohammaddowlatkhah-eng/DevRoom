"""
Main window for DevRoom & DevRoom Team.
Unified pro-grade IDE layout that preserves 100% of existing DevRoom features
while integrating LAN Team Mode (Host/Join, Members Panel, Chat & File Transfer
Sidebar, Live Presence, Follow Member, and CRDT DocumentAdapter).
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from agent.context import get_context
from ai.client import AIClientError, LlamaClient
from app.config import get_config
from app.constants import (
    AI_PANEL_DEFAULT_WIDTH,
    AI_PANEL_MIN_WIDTH,
    APP_ICON_ICO,
    APP_LOGO_PNG,
    APP_TITLE,
    APP_VERSION,
    DEFAULT_WINDOW_SIZE,
    EventTopic,
    FILE_TREE_DEFAULT_WIDTH,
    FILE_TREE_MIN_WIDTH,
    MIN_WINDOW_SIZE,
    USER_DATA_ROOT,
)
from core.events import get_bus
from core.file_ops import backup_file
from core.project_index import ProjectIndex, SymbolEntry
from core.project_management import get_project_store
from core.workspace import get_workspace
from team.ai_share import get_ai_share_service
from team.collaboration.document_adapter import DocumentAdapter
from team.manager import get_team_manager
from team.project_sync import get_project_share_service
from team.media.service import get_media_service, room_display_name
from team.media.video import VIDEO_STREAM_CAMERA, VIDEO_STREAM_SCREEN
from team.presence.follow import get_follow_controller
from team.presence.tracker import get_presence_tracker
from team.session import TeamConnectionMode
from team.session_share import get_session_share_service
from ui.common.file_icons import file_icon
from ui.common.icons import (
    make_icon,
    register_refresher,
    set_icon,
    set_label_icon,
    set_tab_icon,
)
from ui.team.chat_sidebar import TeamChatSidebar
from ui.team.host_join_dialog import HostJoinDialog
from ui.team.lobby_panel import LobbyDialog
from ui.team.members_panel import TeamMembersPanel
from ui.team.voice_panel import TeamVoicePanel
from ui.widgets.ai_panel import AIPanel
from ui.widgets.command_palette import CommandPalette, PaletteEntry, ProjectIndexWorker
from ui.widgets.editor import EditorWidget
from ui.widgets.file_tree import FileTreeWidget
from ui.widgets.inline_assist import InlineAssistant
from ui.widgets.settings_dialog import SettingsDialog
from ui.widgets.tab_manager import attach_tab_close_button, tab_index_for_button
from ui.widgets.terminal import TerminalWidget
from ui.widgets.touch_keyboard import TouchModeController
from ui.theme_manager import active_touch_mode, set_touch_mode

logger = logging.getLogger(__name__)

_CODE_EXTRACT_RE = re.compile(r"```(?:python|py)?\n(.*?)```", re.DOTALL)
_MENU_MNEMONIC_RE = re.compile(r"&(?=[A-Za-z0-9])")
_PALETTE_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _clean_menu_text(text: str) -> str:
    """Strip Qt mnemonic ampersands while keeping literal ``&`` (e.g. ``AI Debug & Fix``)."""
    return _MENU_MNEMONIC_RE.sub("", text or "").strip()


def _palette_slug(text: str) -> str:
    return _PALETTE_SLUG_RE.sub("-", (text or "").lower()).strip("-")


# Extra search synonyms so the palette finds commands by what users call them.
_PALETTE_KEYWORDS: dict[str, str] = {
    "new file": "create add untitled",
    "open file": "load browse",
    "open folder": "project workspace directory",
    "save": "write persist",
    "save as": "saveas",
    "close tab": "close editor",
    "exit": "quit close app",
    "undo": "revert",
    "redo": "repeat",
    "command palette": "search find quick open goto fuzzy",
    "toggle ai panel": "assistant chat llm sidebar",
    "toggle terminal": "shell console command prompt",
    "toggle team members panel": "participants people",
    "toggle team chat & files": "messages transfer",
    "toggle team voice & video": "audio call mic camera screen share",
    "touch mode": "on-screen keyboard tablet big large",
    "touch mode (on-screen keyboard)": "tablet keyboard big large on-screen",
    "toggle full screen": "maximize f11",
    "run current file": "execute python f5",
    "ai debug & fix current file": "bug fix scan f9",
    "model manager": "models gguf llm load ai",
    "settings": "preferences options config",
    "host a team session": "server create lan share",
    "join a team session": "connect client lan peer",
    "team members": "participants people",
    "team chat & transfers": "messages files",
    "team voice, camera & screen": "audio call mic video",
    "leave team": "disconnect exit session",
    "stop hosting": "close server end session",
    "about devroom": "info version",
    "project manager": "project management kanban board tasks todo sprint milestone backlog plan",
    "new task": "create add todo ticket issue backlog kanban",
    "new project": "create add workspace folder",
    "import current workspace as project": "link folder workspace create project",
}


def _palette_extra_keywords(title: str) -> str:
    low = title.lower().strip()
    if low in _PALETTE_KEYWORDS:
        return _PALETTE_KEYWORDS[low]
    trimmed = low.replace("…", "...")
    if trimmed.endswith("..."):
        trimmed = trimmed[:-3].strip()
    return _PALETTE_KEYWORDS.get(trimmed, "")


class _AIDebugWorker(QThread):
    """Asks the local LLM to inspect and fix bugs in the current file."""

    debug_ready = Signal(str, str, bool)  # (fixed_code, summary, was_truncated)
    debug_failed = Signal(str)

    def __init__(
        self,
        client: LlamaClient,
        filename: str,
        code: str,
        continue_from: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._filename = filename
        self._code = code
        self._continue_from = continue_from

    def run(self) -> None:
        system = (
            "You are an expert Python debugger. Analyze the user's Python code, "
            "fix all syntax errors, runtime bugs, and logical flaws, and return:\n"
            "1. The complete Python code inside a ```python ... ``` block.\n"
            "2. A brief bulleted summary of what was fixed."
        )
        if self._continue_from:
            user = (
                f"File: {self._filename}\n"
                f"Your previous debug output stopped early. Here is the code produced so far:\n"
                f"```python\n{self._continue_from}\n```\n\n"
                f"Original file code:\n```python\n{self._code}\n```\n\n"
                f"Complete all remaining lines and return the full corrected code inside ```python ... ```."
            )
        else:
            user = f"File: {self._filename}\n\n```python\n{self._code}\n```"

        try:
            resp = self._client.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.1,
                max_tokens=4096,
            )
            choice = (resp.get("choices") or [{}])[0]
            finish_reason = (choice.get("finish_reason") or "").strip().lower()
            reply = choice.get("message", {}).get("content", "")
            m = _CODE_EXTRACT_RE.search(reply)
            if m:
                fixed_code = m.group(1).strip("\r\n")
                summary = _CODE_EXTRACT_RE.sub("", reply).strip()
            else:
                unclosed = re.search(r"```(?:python|py)?\n(.*)", reply, re.DOTALL)
                if unclosed:
                    fixed_code = unclosed.group(1).strip("\r\n")
                    summary = reply[: unclosed.start()].strip()
                else:
                    fixed_code = ""
                    summary = reply.strip()

            self.debug_ready.emit(
                fixed_code,
                summary or "Debug scan completed.",
                finish_reason == "length",
            )
        except AIClientError as exc:
            self.debug_failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.debug_failed.emit(str(exc))


class MainWindow(QMainWindow):
    """The DevRoom & DevRoom Team main application window."""

    _team_state_signal = Signal(str, str)
    _follow_nav_signal = Signal(str, int, int)
    _follow_badge_signal = Signal(str)
    _ai_share_signal = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self._config = get_config()
        self._workspace = get_workspace()
        self._team_manager = get_team_manager()
        self._presence = get_presence_tracker()
        self._follow = get_follow_controller()

        # Team project sharing + host-shared local AI services.
        self._project_share = get_project_share_service()
        self._ai_share = get_ai_share_service()
        self._session_share = get_session_share_service()
        self._local_ai_available = False
        self._local_ai_model = ""
        self._external_ai_active = False
        self._external_ai_url = ""
        self._remote_ai_client: Optional[LlamaClient] = None

        self._ai_client: Optional[LlamaClient] = None
        self._inline_assists: dict[EditorWidget, InlineAssistant] = {}
        self._doc_adapters: dict[EditorWidget, DocumentAdapter] = {}
        self._debug_worker: Optional[_AIDebugWorker] = None
        self._pm_window = None
        self._untitled_counter = 1
        self._was_maximized_before_fullscreen = False

        # Command Palette project index (lazy background scan)
        self._project_index = ProjectIndex()
        self._project_index_worker: Optional[ProjectIndexWorker] = None
        self._project_index_loaded_at = 0.0
        self._index_refresh_pending = False
        self._palette_model_cache: Optional[tuple[str, float, list, float]] = None
        self._palette_model_worker = None

        self.setWindowTitle(f"{APP_TITLE} · v{APP_VERSION} · Team LAN")
        self.setMinimumSize(*MIN_WINDOW_SIZE)
        self.resize(*DEFAULT_WINDOW_SIZE)

        self._apply_icon()
        self._build_ui()
        self._build_command_palette()
        self._build_menu()
        self._build_toolbar()
        self._build_statusbar()
        self._connect_events()
        self._restore_window_state()
        self._apply_team_ui_state(self._team_manager.state.mode.value, "")
        self._kb_focus_mode = False
        self._kb_saved_panels: dict[QWidget, bool] = {}
        self._kb_saved_sizes: Optional[tuple[list[int], list[int]]] = None
        self._pending_splitter_sizes: Optional[tuple[list[int], list[int]]] = None
        self._kb_saved_menu_max_height: Optional[int] = None
        self._load_status_shown = False
        self._last_load_status_text = ""
        self._load_progress_timer = QTimer(self)
        self._load_progress_timer.setInterval(200)
        self._load_progress_timer.timeout.connect(self._poll_model_load_progress)
        self._load_progress_timer.start()
        self.touch_controller = TouchModeController(self)
        self.touch_controller.visibility_changed.connect(self._on_keyboard_visibility_changed)
        self.touch_controller.keyboard_opening.connect(self._on_keyboard_opening)
        register_refresher(self, lambda win: win._apply_touch_ui())
        register_refresher(self, lambda win: win._refresh_editor_tab_icons())
        self._apply_touch_ui()
        # Connect to an external OpenAI-compatible server when configured;
        # otherwise keep the existing local-only startup behavior.
        self._apply_ai_backend_config()

    def _apply_icon(self) -> None:
        if APP_ICON_ICO.exists():
            self.setWindowIcon(QIcon(str(APP_ICON_ICO)))
        elif APP_LOGO_PNG.exists():
            self.setWindowIcon(QIcon(str(APP_LOGO_PNG)))

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Sleek Team Mode Ribbon (shown when a LAN session is active)
        self.team_ribbon = QFrame()
        self.team_ribbon.setStyleSheet(
            "QFrame#team_ribbon {"
            "  background-color: #181926;"
            "  border-bottom: 1px solid #363a4f;"
            "}"
        )
        self.team_ribbon.setObjectName("team_ribbon")
        ribbon_layout = QHBoxLayout(self.team_ribbon)
        ribbon_layout.setContentsMargins(12, 5, 12, 5)
        ribbon_layout.setSpacing(8)

        self.ribbon_status_lbl = QLabel("LAN Team Active")
        self.ribbon_status_lbl.setStyleSheet(
            "color: #a6da95; font-weight: bold; font-size: 12px; background: transparent;"
        )
        ribbon_layout.addWidget(self.ribbon_status_lbl, stretch=1)

        self.ribbon_follow_lbl = QLabel("")
        self.ribbon_follow_lbl.setStyleSheet(
            "color: #f5bde6; font-weight: bold; font-size: 11px; background: transparent;"
        )
        self.ribbon_follow_lbl.hide()
        ribbon_layout.addWidget(self.ribbon_follow_lbl)

        self.ribbon_unfollow_btn = QPushButton("Unfollow")
        self.ribbon_unfollow_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(self.ribbon_unfollow_btn, "stop-circle", "danger", 13)
        self.ribbon_unfollow_btn.clicked.connect(self._on_unfollow_clicked)
        self.ribbon_unfollow_btn.hide()
        ribbon_layout.addWidget(self.ribbon_unfollow_btn)

        ribbon_chat_btn = QPushButton("Chat & Files")
        ribbon_chat_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(ribbon_chat_btn, "message-circle", "accent", 13)
        ribbon_chat_btn.clicked.connect(self._toggle_team_chat_sidebar)
        ribbon_layout.addWidget(ribbon_chat_btn)
        self.ribbon_chat_btn = ribbon_chat_btn

        ribbon_voice_btn = QPushButton("Voice")
        ribbon_voice_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(ribbon_voice_btn, "phone", "teal", 13)
        ribbon_voice_btn.setToolTip("Open Team Voice, Camera & Screen Sharing")
        ribbon_voice_btn.clicked.connect(self._toggle_team_voice_panel)
        ribbon_layout.addWidget(ribbon_voice_btn)
        self.ribbon_voice_btn = ribbon_voice_btn

        ribbon_members_btn = QPushButton("Members")
        ribbon_members_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(ribbon_members_btn, "users", "accent", 13)
        ribbon_members_btn.clicked.connect(self._toggle_team_members_panel)
        ribbon_layout.addWidget(ribbon_members_btn)

        self.ribbon_lobby_btn = QPushButton("Lobby")
        self.ribbon_lobby_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(self.ribbon_lobby_btn, "user-clock", "warn", 13)
        self.ribbon_lobby_btn.setToolTip(
            "Open the Waiting Room to approve or deny pending join requests"
        )
        self.ribbon_lobby_btn.clicked.connect(self._open_lobby_dialog)
        self.ribbon_lobby_btn.hide()
        ribbon_layout.addWidget(self.ribbon_lobby_btn)

        ribbon_session_btn = QPushButton("Session")
        ribbon_session_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        set_icon(ribbon_session_btn, "settings", None, 13)
        ribbon_session_btn.clicked.connect(lambda: self._open_host_join_dialog(0))
        ribbon_layout.addWidget(ribbon_session_btn)

        self.team_ribbon.hide()
        root_layout.addWidget(self.team_ribbon)

        # Main 3-pane IDE splitter
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)

        # Left pane: File Explorer + Team Members Panel
        left_splitter = QSplitter(Qt.Orientation.Vertical)
        left_splitter.setChildrenCollapsible(False)
        left_splitter.setMinimumWidth(FILE_TREE_MIN_WIDTH)

        self.file_tree = FileTreeWidget()
        self.file_tree.file_open_requested.connect(self._open_editor_for_path)
        left_splitter.addWidget(self.file_tree)

        self.team_members_panel = TeamMembersPanel(manager=self._team_manager)
        self.team_members_panel.host_join_requested.connect(lambda: self._open_host_join_dialog(0))
        self.team_members_panel.setVisible(False)
        left_splitter.addWidget(self.team_members_panel)
        left_splitter.setSizes([520, 260])
        self.left_pane = left_splitter

        self.main_splitter.addWidget(left_splitter)

        # Center pane: Editor Tabs + Integrated Terminal
        center_splitter = QSplitter(Qt.Orientation.Vertical)
        center_splitter.setChildrenCollapsible(False)
        self._center_splitter = center_splitter

        self.editor_tabs = QTabWidget()
        self.editor_tabs.setTabsClosable(True)
        self.editor_tabs.setMovable(True)
        self.editor_tabs.setDocumentMode(True)
        self.editor_tabs.tabCloseRequested.connect(self._on_tab_close_requested)
        self.editor_tabs.currentChanged.connect(self._on_tab_changed)

        tab_bar = self.editor_tabs.tabBar()
        tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)

        center_splitter.addWidget(self.editor_tabs)

        self.terminal = TerminalWidget()
        center_splitter.addWidget(self.terminal)

        center_splitter.setSizes([600, 220])
        self.main_splitter.addWidget(center_splitter)

        # Right pane: Clean tabbed dock for AI Panel & Team Chat/Transfers Sidebar
        self.right_tabs = QTabWidget()
        self.right_tabs.setDocumentMode(True)
        self.right_tabs.setMinimumWidth(AI_PANEL_MIN_WIDTH)

        self.ai_panel = AIPanel()
        self.ai_panel.file_open_requested.connect(self._open_editor_for_path)
        self.right_tabs.addTab(self.ai_panel, "AI")
        set_tab_icon(self.right_tabs, 0, "sparkles", "accent", 16)

        self.team_chat_sidebar = TeamChatSidebar(manager=self._team_manager)
        self.team_chat_sidebar.open_file_requested.connect(self._open_editor_for_path)
        self.right_tabs.addTab(self.team_chat_sidebar, "Team Chat")
        set_tab_icon(self.right_tabs, 1, "message-circle", "teal", 16)

        self.team_voice_panel = TeamVoicePanel(
            manager=self._team_manager, service=get_media_service()
        )
        self.right_tabs.addTab(self.team_voice_panel, "Voice")
        set_tab_icon(self.right_tabs, 2, "phone", "teal", 16)

        self.main_splitter.addWidget(self.right_tabs)

        self.main_splitter.setSizes([
            FILE_TREE_DEFAULT_WIDTH,
            800,
            AI_PANEL_DEFAULT_WIDTH,
        ])
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)

        root_layout.addWidget(self.main_splitter, stretch=1)

    def _build_menu(self) -> None:
        menubar = self.menuBar()

        # File menu
        file_menu = menubar.addMenu("&File")
        set_icon(file_menu, "folder", "accent", 15)

        new_file_action = QAction("New File", self)
        set_icon(new_file_action, "file-plus", None, 15)
        new_file_action.setShortcut(QKeySequence.StandardKey.New)
        new_file_action.triggered.connect(self._on_new_file)
        file_menu.addAction(new_file_action)

        open_file_action = QAction("Open File…", self)
        set_icon(open_file_action, "file-search", None, 15)
        open_file_action.setShortcut(QKeySequence.StandardKey.Open)
        open_file_action.triggered.connect(self._on_open_file)
        file_menu.addAction(open_file_action)

        open_folder_action = QAction("Open Folder…", self)
        set_icon(open_folder_action, "folder-open", "accent", 15)
        open_folder_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        open_folder_action.triggered.connect(self._on_open_folder)
        file_menu.addAction(open_folder_action)

        file_menu.addSeparator()

        save_action = QAction("Save", self)
        set_icon(save_action, "save", None, 15)
        save_action.setShortcut(QKeySequence.StandardKey.Save)
        save_action.triggered.connect(self._on_save)
        file_menu.addAction(save_action)

        save_as_action = QAction("Save As…", self)
        set_icon(save_as_action, "save-all", None, 15)
        save_as_action.setShortcut(QKeySequence.StandardKey.SaveAs)
        save_as_action.triggered.connect(self._on_save_as)
        file_menu.addAction(save_as_action)

        file_menu.addSeparator()

        close_tab_action = QAction("Close Tab", self)
        set_icon(close_tab_action, "x", None, 15)
        close_tab_action.setShortcut(QKeySequence("Ctrl+W"))
        close_tab_action.triggered.connect(
            lambda: self._on_tab_close_requested(self.editor_tabs.currentIndex())
        )
        file_menu.addAction(close_tab_action)

        exit_action = QAction("Exit", self)
        set_icon(exit_action, "log-out", "danger", 15)
        exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        # Edit menu
        edit_menu = menubar.addMenu("&Edit")
        set_icon(edit_menu, "edit", "accent", 15)
        undo_action = QAction("Undo", self)
        set_icon(undo_action, "undo", None, 15)
        undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        undo_action.triggered.connect(self._on_undo)
        edit_menu.addAction(undo_action)

        redo_action = QAction("Redo", self)
        set_icon(redo_action, "redo", None, 15)
        redo_action.setShortcut(QKeySequence.StandardKey.Redo)
        redo_action.triggered.connect(self._on_redo)
        edit_menu.addAction(redo_action)

        # View menu
        view_menu = menubar.addMenu("&View")
        set_icon(view_menu, "layout", "accent", 15)

        command_palette_action = QAction("Command Palette…", self)
        set_icon(command_palette_action, "cmd", "accent", 15)
        command_palette_action.setShortcut(QKeySequence("Ctrl+K"))
        command_palette_action.setStatusTip(
            "Search and run commands, jump to files and Python symbols (Ctrl+K)"
        )
        command_palette_action.triggered.connect(lambda: self._open_command_palette())
        view_menu.addAction(command_palette_action)
        self.command_palette_action = command_palette_action

        view_menu.addSeparator()

        toggle_ai_action = QAction("Toggle AI Panel", self)
        set_icon(toggle_ai_action, "sparkles", None, 15)
        toggle_ai_action.setShortcut(QKeySequence("Ctrl+Shift+A"))
        toggle_ai_action.triggered.connect(self._toggle_ai_panel)
        view_menu.addAction(toggle_ai_action)

        toggle_terminal_action = QAction("Toggle Terminal", self)
        set_icon(toggle_terminal_action, "terminal", None, 15)
        toggle_terminal_action.setShortcut(QKeySequence("Ctrl+`"))
        toggle_terminal_action.triggered.connect(self._toggle_terminal)
        view_menu.addAction(toggle_terminal_action)

        toggle_team_members_action = QAction("Toggle Team Members Panel", self)
        set_icon(toggle_team_members_action, "users", None, 15)
        toggle_team_members_action.triggered.connect(self._toggle_team_members_panel)
        view_menu.addAction(toggle_team_members_action)

        toggle_team_chat_action = QAction("Toggle Team Chat & Files", self)
        set_icon(toggle_team_chat_action, "message-square", None, 15)
        toggle_team_chat_action.triggered.connect(self._toggle_team_chat_sidebar)
        view_menu.addAction(toggle_team_chat_action)
        self.toggle_team_chat_action = toggle_team_chat_action

        toggle_team_voice_action = QAction("Toggle Team Voice & Video", self)
        set_icon(toggle_team_voice_action, "phone", None, 15)
        toggle_team_voice_action.triggered.connect(self._toggle_team_voice_panel)
        view_menu.addAction(toggle_team_voice_action)
        self.toggle_team_voice_action = toggle_team_voice_action

        view_menu.addSeparator()

        self.touch_mode_action = QAction("Touch Mode (On-Screen Keyboard)", self)
        set_icon(self.touch_mode_action, "keyboard", "accent", 15, touch_size=24)
        self.touch_mode_action.setCheckable(True)
        self.touch_mode_action.setChecked(active_touch_mode())
        self.touch_mode_action.setStatusTip(
            "Toggle the large touch-friendly UI and the custom programming keyboard"
        )
        self.touch_mode_action.triggered.connect(self._on_touch_mode_action_toggled)
        view_menu.addAction(self.touch_mode_action)

        view_menu.addSeparator()

        fullscreen_action = QAction("Toggle Full Screen", self)
        set_icon(fullscreen_action, "fullscreen", "accent", 15)
        fullscreen_action.setShortcut(QKeySequence("F11"))
        fullscreen_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        fullscreen_action.setStatusTip("Enter or leave full screen (F11)")
        fullscreen_action.triggered.connect(self._toggle_fullscreen)
        view_menu.addAction(fullscreen_action)
        self.fullscreen_action = fullscreen_action

        # Run menu
        run_menu = menubar.addMenu("&Run")
        set_icon(run_menu, "play", "success", 15)

        run_action = QAction("Run Current File", self)
        set_icon(run_action, "play", "success", 15)
        run_action.setShortcut(QKeySequence("F5"))
        run_action.triggered.connect(self._on_run_file)
        run_menu.addAction(run_action)

        debug_action = QAction("AI Debug & Fix Current File", self)
        set_icon(debug_action, "bug", "danger", 15)
        debug_action.setShortcut(QKeySequence("F9"))
        debug_action.triggered.connect(self._on_debug_file)
        run_menu.addAction(debug_action)

        # Project menu (built-in Project Management)
        project_menu = menubar.addMenu("&Project")
        set_icon(project_menu, "kanban", "pink", 15)

        project_manager_action = QAction("Project Manager…", self)
        set_icon(project_manager_action, "kanban", "pink", 15)
        project_manager_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        project_manager_action.setStatusTip(
            "Open the Project Manager (projects, kanban board & tasks)"
        )
        project_manager_action.triggered.connect(self._on_open_project_manager)
        project_menu.addAction(project_manager_action)
        self.project_manager_action = project_manager_action

        new_task_action = QAction("New Task…", self)
        set_icon(new_task_action, "plus-circle", "accent", 15)
        new_task_action.setShortcut(QKeySequence("Ctrl+Shift+T"))
        new_task_action.setStatusTip("Create a new task in the Project Manager")
        new_task_action.triggered.connect(self._on_new_project_task)
        project_menu.addAction(new_task_action)

        new_project_action = QAction("New Project…", self)
        set_icon(new_project_action, "folder-plus", "accent", 15)
        new_project_action.setStatusTip("Create a new project in the Project Manager")
        new_project_action.triggered.connect(self._on_new_project)
        project_menu.addAction(new_project_action)

        project_menu.addSeparator()

        import_workspace_action = QAction("Import Current Workspace as Project", self)
        set_icon(import_workspace_action, "folder-open", "teal", 15)
        import_workspace_action.setStatusTip(
            "Create or select a project linked to the currently open folder"
        )
        import_workspace_action.triggered.connect(self._on_import_workspace_project)
        project_menu.addAction(import_workspace_action)

        # AI menu
        ai_menu = menubar.addMenu("&AI")
        set_icon(ai_menu, "sparkles", "accent", 15)

        model_manager_action = QAction("Model Manager…", self)
        set_icon(model_manager_action, "box", None, 15)
        model_manager_action.setShortcut(QKeySequence("Ctrl+M"))
        model_manager_action.triggered.connect(self._on_open_model_manager)
        ai_menu.addAction(model_manager_action)

        model_hub_action = QAction("Model Hub — Suggested Models…", self)
        set_icon(model_hub_action, "sparkles", "teal", 15)
        model_hub_action.setToolTip(
            "Browse curated local models tagged by capability and required RAM/VRAM, "
            "with resumable verified downloads."
        )
        model_hub_action.triggered.connect(self._on_open_model_hub)
        ai_menu.addAction(model_hub_action)

        undo_agent_action = QAction("Undo Last Agent Turn", self)
        set_icon(undo_agent_action, "undo", "warn", 15)
        undo_agent_action.setToolTip(
            "Revert every file created, edited, moved, copied or deleted by the "
            "agent's most recent turn in the open project."
        )
        undo_agent_action.triggered.connect(self._on_undo_last_agent_turn)
        ai_menu.addAction(undo_agent_action)

        ai_menu.addSeparator()

        settings_action = QAction("Settings…", self)
        set_icon(settings_action, "settings", None, 15)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self._on_open_settings)
        ai_menu.addAction(settings_action)

        # Team menu (DevRoom Team LAN Collaboration)
        team_menu = menubar.addMenu("&Team")
        set_icon(team_menu, "users", "teal", 15)

        host_session_action = QAction("Host a Team Session…", self)
        set_icon(host_session_action, "server", "success", 15)
        host_session_action.triggered.connect(lambda: self._open_host_join_dialog(0))
        team_menu.addAction(host_session_action)

        join_session_action = QAction("Join a Team Session…", self)
        set_icon(join_session_action, "link", "accent", 15)
        join_session_action.triggered.connect(lambda: self._open_host_join_dialog(1))
        team_menu.addAction(join_session_action)

        team_menu.addSeparator()

        members_action = QAction("Team Members", self)
        set_icon(members_action, "users", None, 15)
        members_action.triggered.connect(self._toggle_team_members_panel)
        team_menu.addAction(members_action)

        chat_action = QAction("Team Chat & Transfers", self)
        set_icon(chat_action, "message-circle", None, 15)
        chat_action.triggered.connect(self._toggle_team_chat_sidebar)
        team_menu.addAction(chat_action)
        self.team_chat_action = chat_action

        voice_action = QAction("Team Voice, Camera & Screen", self)
        set_icon(voice_action, "phone", None, 15)
        voice_action.triggered.connect(self._toggle_team_voice_panel)
        team_menu.addAction(voice_action)
        self.team_voice_action = voice_action

        team_menu.addSeparator()

        self.share_chat_action = QAction("Share Current AI Chat with Team", self)
        set_icon(self.share_chat_action, "share-2", "accent", 15)
        self.share_chat_action.triggered.connect(self._on_share_ai_chat)
        team_menu.addAction(self.share_chat_action)

        self.team_chats_action = QAction("Team Shared Chats…", self)
        set_icon(self.team_chats_action, "message-square", "teal", 15)
        self.team_chats_action.triggered.connect(self._on_open_team_shared_chats)
        team_menu.addAction(self.team_chats_action)

        team_menu.addSeparator()

        self.leave_team_action = QAction("Leave Team", self)
        set_icon(self.leave_team_action, "log-out", "danger", 15)
        self.leave_team_action.setEnabled(False)
        self.leave_team_action.triggered.connect(self._on_leave_or_stop_team)
        team_menu.addAction(self.leave_team_action)

        self.stop_hosting_action = QAction("Stop Hosting", self)
        set_icon(self.stop_hosting_action, "stop-circle", "danger", 15)
        self.stop_hosting_action.setEnabled(False)
        self.stop_hosting_action.triggered.connect(self._on_leave_or_stop_team)
        team_menu.addAction(self.stop_hosting_action)

        # Help menu
        help_menu = menubar.addMenu("&Help")
        set_icon(help_menu, "help-circle", "accent", 15)

        onboarding_action = QAction("First-run Setup Guide…", self)
        set_icon(onboarding_action, "play-circle", "success", 15)
        onboarding_action.setToolTip(
            "Show the setup guide again: hardware summary, recommended models and disk space."
        )
        onboarding_action.triggered.connect(self._on_open_onboarding)
        help_menu.addAction(onboarding_action)

        dashboard_action = QAction("System Dashboard & Diagnostics…", self)
        set_icon(dashboard_action, "activity", "teal", 15)
        dashboard_action.setToolTip(
            "Live system/hardware/AI status, quick benchmark and one-click redacted "
            "diagnostics bundle export."
        )
        dashboard_action.triggered.connect(self._on_open_system_dashboard)
        help_menu.addAction(dashboard_action)

        help_menu.addSeparator()

        about_action = QAction("About DevRoom", self)
        set_icon(about_action, "info", None, 15)
        about_action.triggered.connect(self._on_about)
        help_menu.addAction(about_action)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main", self)
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(17, 17))
        self.addToolBar(toolbar)
        self._toolbar = toolbar

        palette_action = QAction("Search", self)
        set_icon(palette_action, "search", "accent", 17, touch_size=24)
        palette_action.setToolTip(
            "Command Palette (Ctrl+K) — search commands, files and symbols"
        )
        palette_action.triggered.connect(lambda: self._open_command_palette())
        toolbar.addAction(palette_action)
        toolbar.addSeparator()
        self.palette_toolbar_action = palette_action

        open_action = QAction("Open", self)
        set_icon(open_action, "folder-open", "accent", 17, touch_size=24)
        open_action.triggered.connect(self._on_open_file)
        toolbar.addAction(open_action)

        save_action = QAction("Save", self)
        set_icon(save_action, "save", None, 17, touch_size=24)
        save_action.triggered.connect(self._on_save)
        toolbar.addAction(save_action)

        toolbar.addSeparator()

        run_action = QAction("Run", self)
        set_icon(run_action, "play", "success", 17, touch_size=24)
        run_action.triggered.connect(self._on_run_file)
        toolbar.addAction(run_action)

        debug_action = QAction("AI Debug", self)
        set_icon(debug_action, "bug", "danger", 17, touch_size=24)
        debug_action.setToolTip("Scan and fix bugs in the current file using AI")
        debug_action.triggered.connect(self._on_debug_file)
        toolbar.addAction(debug_action)

        toolbar.addSeparator()

        projects_action = QAction("Projects", self)
        set_icon(projects_action, "kanban", "pink", 17, touch_size=24)
        projects_action.setToolTip(
            "Project Manager — projects, kanban board & tasks (Ctrl+Shift+P)"
        )
        projects_action.triggered.connect(self._on_open_project_manager)
        toolbar.addAction(projects_action)
        self.projects_toolbar_action = projects_action

        team_action = QAction("Team", self)
        set_icon(team_action, "users", "teal", 17, touch_size=24)
        team_action.setToolTip("Host or join a LAN team session")
        team_action.triggered.connect(lambda: self._open_host_join_dialog(0))
        toolbar.addAction(team_action)

        chat_tb_action = QAction("Chat", self)
        set_icon(chat_tb_action, "message-circle", "accent", 17, touch_size=24)
        chat_tb_action.setToolTip("Open Team Chat & File Transfers")
        chat_tb_action.triggered.connect(self._toggle_team_chat_sidebar)
        toolbar.addAction(chat_tb_action)
        self.chat_toolbar_action = chat_tb_action

        voice_tb_action = QAction("Voice", self)
        set_icon(voice_tb_action, "phone", "teal", 17, touch_size=24)
        voice_tb_action.setToolTip("Open Team Voice, Camera & Screen Sharing")
        voice_tb_action.triggered.connect(self._toggle_team_voice_panel)
        toolbar.addAction(voice_tb_action)
        self.voice_toolbar_action = voice_tb_action

        ai_action = QAction("AI", self)
        set_icon(ai_action, "sparkles", "purple", 17, touch_size=24)
        ai_action.triggered.connect(self._toggle_ai_panel)
        toolbar.addAction(ai_action)

    def _build_statusbar(self) -> None:
        status = QStatusBar()
        self.setStatusBar(status)

        project_icon = QLabel()
        set_label_icon(project_icon, "folder", "accent", 14)
        status.addWidget(project_icon)
        self.status_project = QLabel("No project")
        status.addWidget(self.status_project)

        self.status_pm = QPushButton("Tasks: —")
        self.status_pm.setObjectName("statusPmButton")
        self.status_pm.setFlat(True)
        self.status_pm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_pm.setToolTip("Open Project Manager")
        self.status_pm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        set_icon(self.status_pm, "kanban", "pink", 14)
        self.status_pm.clicked.connect(self._on_open_project_manager)
        status.addPermanentWidget(self.status_pm)
        self._update_pm_status()

        self.status_touch = QLabel("TOUCH MODE")
        self.status_touch.setObjectName("touchBadge")
        self.status_touch.setToolTip(
            "Touch Mode is on — tap any text input to open the programming keyboard"
        )
        self.status_touch.setVisible(active_touch_mode())
        status.addPermanentWidget(self.status_touch)

        team_icon = QLabel()
        set_label_icon(team_icon, "users", "teal", 14)
        status.addPermanentWidget(team_icon)
        self.status_team = QLabel("Team: Offline")
        status.addPermanentWidget(self.status_team)

        model_icon = QLabel()
        set_label_icon(model_icon, "cpu", "purple", 14)
        status.addPermanentWidget(model_icon)
        self.status_model = QLabel("Model: not loaded")
        status.addPermanentWidget(self.status_model)

        cursor_icon = QLabel()
        set_label_icon(cursor_icon, "hash", "muted", 14)
        status.addPermanentWidget(cursor_icon)
        self.status_cursor = QLabel("Ln 1, Col 1")
        status.addPermanentWidget(self.status_cursor)

    # ── event wiring ─────────────────────────────────────────────────────
    def _connect_events(self) -> None:
        bus = get_bus()
        bus.subscribe(EventTopic.MODEL_LOADED, self._on_model_loaded)
        bus.subscribe(EventTopic.MODEL_UNLOADED, self._on_model_unloaded)
        bus.subscribe(EventTopic.PROJECT_OPENED, self._on_project_opened)
        bus.subscribe(EventTopic.FILE_CREATED, self._on_file_created_event)
        bus.subscribe(EventTopic.FILE_MODIFIED, self._on_file_modified_event)
        bus.subscribe(EventTopic.FILE_DELETED, self._on_file_deleted_event)
        bus.subscribe(EventTopic.RUN_OUTPUT, self._on_run_output)

        self._team_state_signal.connect(
            self._apply_team_ui_state, Qt.ConnectionType.QueuedConnection
        )
        self._follow_nav_signal.connect(
            self._navigate_for_follow, Qt.ConnectionType.QueuedConnection
        )
        self._follow_badge_signal.connect(
            self._update_follow_badge, Qt.ConnectionType.QueuedConnection
        )
        self._ai_share_signal.connect(
            self._on_ai_share_changed, Qt.ConnectionType.QueuedConnection
        )

        bus.subscribe("team.state_changed", self._on_team_state_bus_event)
        bus.subscribe("team.lobby.updated", self._on_team_lobby_bus_event)
        bus.subscribe("team.follow.changed", self._on_follow_bus_event)
        bus.subscribe("team.ai.shared", self._on_ai_share_bus_event)
        self.ai_panel.ai_share_toggled.connect(self._on_host_ai_share_toggled)

        # Show any project share / host AI state that is already active.
        try:
            if self._project_share.shared_root is not None:
                self.file_tree.set_shared_root(
                    self._project_share.shared_root, self._project_share.project_name
                )
        except Exception:  # noqa: BLE001
            logger.debug("Could not restore shared project tree", exc_info=True)

        self._follow.set_navigator(
            lambda rel_path, line, col: self._follow_nav_signal.emit(rel_path, line, col)
        )

    def _on_team_state_bus_event(self, event) -> None:
        mode = str(event.payload.get("mode") or TeamConnectionMode.OFFLINE.value)
        detail = str(event.payload.get("detail") or "")
        self._team_state_signal.emit(mode, detail)

    def _on_team_lobby_bus_event(self, _event) -> None:
        mode = self._team_manager.state.mode.value
        self._team_state_signal.emit(mode, "Waiting room updated")

    def _on_follow_bus_event(self, event) -> None:
        mid = str(event.payload.get("followed_member_id") or "")
        self._follow_badge_signal.emit(mid)

    def _on_ai_share_bus_event(self, event) -> None:
        try:
            self._ai_share_signal.emit(dict(event.payload or {}))
        except RuntimeError:
            pass

    def _update_follow_badge(self, followed_id: str) -> None:
        if not followed_id:
            self.ribbon_follow_lbl.hide()
            self.ribbon_unfollow_btn.hide()
            return
        prof = self._team_manager.state.get_member(followed_id)
        name = prof.display_name if prof else followed_id
        self.ribbon_follow_lbl.setText(f"Following: {name}")
        self.ribbon_follow_lbl.show()
        self.ribbon_unfollow_btn.show()

    def _on_unfollow_clicked(self) -> None:
        self._follow.unfollow()
        self._update_follow_badge("")
        self.team_members_panel.refresh()

    def _apply_team_ui_state(self, mode: str, _detail: str) -> None:
        sess = self._team_manager.state.session
        count = len(self._team_manager.state.members())
        active = self._team_manager.state.is_active
        # While the on-screen keyboard is open the window is in "code only"
        # focus mode; update state/labels but don't pop panels back into view.
        panels_visible = not getattr(self, "_kb_focus_mode", False)

        if mode == TeamConnectionMode.HOSTING.value and sess:
            pending = len(self._team_manager.lobby_requests())
            pending_txt = f" · {pending} waiting" if pending else ""
            self.status_team.setText(f"Host: {sess.session_name} ({count})")
            self.ribbon_status_lbl.setText(
                f"HOSTING · {sess.session_name} ({sess.bind_ip}:{sess.port}) · "
                f"{count} member(s){pending_txt}"
            )
            ribbon_lobby_btn = getattr(self, "ribbon_lobby_btn", None)
            if ribbon_lobby_btn is not None:
                ribbon_lobby_btn.setText(f"Lobby ({pending})" if pending else "Lobby")
                ribbon_lobby_btn.setVisible(panels_visible)
            if panels_visible:
                self.team_ribbon.show()
                self.team_members_panel.setVisible(True)
                self.right_tabs.setVisible(True)
            self.leave_team_action.setEnabled(False)
            self.stop_hosting_action.setEnabled(True)
        elif mode == TeamConnectionMode.CLIENT.value and sess:
            ribbon_lobby_btn = getattr(self, "ribbon_lobby_btn", None)
            if ribbon_lobby_btn is not None:
                ribbon_lobby_btn.hide()
            self.status_team.setText(f"Team: {sess.session_name} ({count})")
            self.ribbon_status_lbl.setText(
                f"CONNECTED · {sess.session_name} ({sess.bind_ip}:{sess.port}) · {count} member(s)"
            )
            if panels_visible:
                self.team_ribbon.show()
                self.team_members_panel.setVisible(True)
                self.right_tabs.setVisible(True)
            self.leave_team_action.setEnabled(True)
            self.stop_hosting_action.setEnabled(False)
        elif mode == TeamConnectionMode.RECONNECTING.value:
            ribbon_lobby_btn = getattr(self, "ribbon_lobby_btn", None)
            if ribbon_lobby_btn is not None:
                ribbon_lobby_btn.hide()
            self.status_team.setText("Team: Reconnecting…")
            self.ribbon_status_lbl.setText("RECONNECTING to LAN Host…")
            if panels_visible:
                self.team_ribbon.show()
        else:
            ribbon_lobby_btn = getattr(self, "ribbon_lobby_btn", None)
            if ribbon_lobby_btn is not None:
                ribbon_lobby_btn.hide()
            self.status_team.setText("Team: Offline")
            if panels_visible:
                self.team_ribbon.hide()
                # Leaving team mode closes the Team Members panel as well.
                self.team_members_panel.setVisible(False)
            self._update_follow_badge("")
            self.leave_team_action.setEnabled(False)
            self.stop_hosting_action.setEnabled(False)
            if not active and panels_visible:
                self.right_tabs.setCurrentWidget(self.ai_panel)

        self._set_team_chat_available(active)
        self._set_team_voice_available(active)
        self.team_members_panel.refresh()
        self._refresh_ai_share_ui()

    # ── keyboard focus mode (code + on-screen keyboard only) ────────────
    def _keyboard_focus_widgets(self) -> list[QWidget]:
        # ``menuBar()`` is collapsed to zero height instead of hidden: hiding it
        # would deactivate WindowShortcut actions such as Ctrl+S while typing.
        return [
            self.left_pane,
            self.right_tabs,
            self.terminal,
            self.team_ribbon,
            self._toolbar,
            self.statusBar(),
        ]

    def _on_keyboard_visibility_changed(self, visible: bool) -> None:
        controller = getattr(self, "touch_controller", None)
        if visible:
            # Only switch the main window into the code + keyboard layout when
            # the keyboard is docked in it AND the user is typing in the code
            # editor.  Dialog keyboards float above their dialog, and inputs in
            # the AI panel / terminal / sidebar keep their own panel visible.
            if controller is None or not controller.is_embedded_in(self):
                return
            target = controller.current_target()
            if target is not None and self.editor_tabs.isAncestorOf(target):
                self._enter_keyboard_focus_mode()
            else:
                self._pending_splitter_sizes = None
                self._exit_keyboard_focus_mode()
        else:
            self._pending_splitter_sizes = None
            self._exit_keyboard_focus_mode()

    def _on_keyboard_opening(self) -> None:
        """Snapshot the editor/terminal split before the keyboard reflows it."""
        if getattr(self, "_kb_focus_mode", False):
            return
        try:
            self._pending_splitter_sizes = (
                list(self.main_splitter.sizes()),
                list(self._center_splitter.sizes()),
            )
        except Exception:  # noqa: BLE001
            self._pending_splitter_sizes = None

    def _enter_keyboard_focus_mode(self) -> None:
        """Split the window into just the code editor + the keyboard.

        While the on-screen keyboard is open every side panel (file explorer,
        AI / Team Chat dock, terminal, team ribbon and toolbar) is hidden so the
        editor spans the full width above the keyboard.  Previous visibility and
        splitter sizes are stored so everything comes back when the keyboard
        closes.
        """
        if getattr(self, "_kb_focus_mode", False):
            return
        self._kb_focus_mode = True
        self._kb_saved_panels = {}
        pending = getattr(self, "_pending_splitter_sizes", None)
        self._pending_splitter_sizes = None
        if pending is not None:
            self._kb_saved_sizes = pending
        else:
            try:
                self._kb_saved_sizes = (
                    list(self.main_splitter.sizes()),
                    list(self._center_splitter.sizes()),
                )
            except Exception:  # noqa: BLE001
                self._kb_saved_sizes = None
        for widget in self._keyboard_focus_widgets():
            if widget is None:
                continue
            self._kb_saved_panels[widget] = widget.isVisible()
            widget.hide()
        menu_bar = self.menuBar()
        if menu_bar is not None:
            self._kb_saved_menu_max_height = menu_bar.maximumHeight()
            menu_bar.setFixedHeight(0)

    def _exit_keyboard_focus_mode(self) -> None:
        """Restore all panels that were hidden when the keyboard opened."""
        if not getattr(self, "_kb_focus_mode", False):
            return
        self._kb_focus_mode = False
        self._pending_splitter_sizes = None
        saved = self._kb_saved_panels
        self._kb_saved_panels = {}
        for widget, was_visible in saved.items():
            try:
                widget.setVisible(was_visible)
            except RuntimeError:
                pass
        saved_menu_h = self._kb_saved_menu_max_height
        self._kb_saved_menu_max_height = None
        menu_bar = self.menuBar()
        if menu_bar is not None and saved_menu_h is not None:
            try:
                menu_bar.setMaximumHeight(saved_menu_h)
                menu_bar.setMinimumHeight(0)
            except RuntimeError:
                pass
        sizes = self._kb_saved_sizes
        self._kb_saved_sizes = None
        if sizes is not None:
            self._restore_splitter_sizes(sizes)
            # Re-apply once the event loop has laid the restored panes out.
            QTimer.singleShot(0, lambda s=sizes: self._restore_splitter_sizes(s))
        # Re-sync team-only chrome (ribbon / members / chat tab) in case the
        # team state changed while the panels were hidden.
        try:
            self._apply_team_ui_state(self._team_manager.state.mode.value, "")
        except Exception:  # noqa: BLE001
            logger.exception("Failed to re-sync team UI after closing keyboard")

    def _restore_splitter_sizes(self, sizes: tuple[list[int], list[int]]) -> None:
        if getattr(self, "_kb_focus_mode", False):
            return
        try:
            self.main_splitter.setSizes(sizes[0])
            self._center_splitter.setSizes(sizes[1])
        except Exception:  # noqa: BLE001
            pass

    def _set_team_chat_available(self, available: bool) -> None:
        """Team Chat UI is only usable while a LAN team session is active.

        In solo/offline mode the Chat toolbar button and both menu entries are
        disabled and the "Team Chat" tab is removed from the right dock; as soon
        as the user hosts or joins a team the tab and actions come back.
        """
        available = bool(available)
        self.toggle_team_chat_action.setEnabled(available)
        self.team_chat_action.setEnabled(available)
        self.chat_toolbar_action.setEnabled(available)
        for attr in ("share_chat_action", "team_chats_action"):
            action = getattr(self, attr, None)
            if action is not None:
                action.setEnabled(available)
                action.setToolTip(
                    ""
                    if available
                    else "Shared AI chats are available only in a team session"
                )
        ribbon_btn = getattr(self, "ribbon_chat_btn", None)
        if ribbon_btn is not None:
            ribbon_btn.setEnabled(available)
        tip = (
            "Open Team Chat & File Transfers"
            if available
            else "Team Chat is available only after you host or join a team session"
        )
        self.chat_toolbar_action.setToolTip(tip)
        self.toggle_team_chat_action.setToolTip(tip)
        self.team_chat_action.setToolTip(tip)

        idx = self.right_tabs.indexOf(self.team_chat_sidebar)
        if available:
            if idx < 0:
                idx = self.right_tabs.addTab(self.team_chat_sidebar, "Team Chat")
                set_tab_icon(self.right_tabs, idx, "message-circle", "teal", 16)
        elif idx >= 0:
            if self.right_tabs.currentWidget() is self.team_chat_sidebar:
                self.right_tabs.setCurrentWidget(self.ai_panel)
            self.right_tabs.removeTab(idx)

    def _set_team_voice_available(self, available: bool) -> None:
        """Voice & Video UI follows the same active-session rule as Team Chat."""
        available = bool(available)
        self.toggle_team_voice_action.setEnabled(available)
        self.team_voice_action.setEnabled(available)
        self.voice_toolbar_action.setEnabled(available)
        ribbon_btn = getattr(self, "ribbon_voice_btn", None)
        if ribbon_btn is not None:
            ribbon_btn.setEnabled(available)
        tip = (
            "Open Team Voice, Camera & Screen Sharing"
            if available
            else "Voice & Video is available only after you host or join a team session"
        )
        self.voice_toolbar_action.setToolTip(tip)
        self.toggle_team_voice_action.setToolTip(tip)
        self.team_voice_action.setToolTip(tip)

        idx = self.right_tabs.indexOf(self.team_voice_panel)
        if available:
            if idx < 0:
                idx = self.right_tabs.addTab(self.team_voice_panel, "Voice")
                set_tab_icon(self.right_tabs, idx, "phone", "teal", 16)
        elif idx >= 0:
            if self.right_tabs.currentWidget() is self.team_voice_panel:
                self.right_tabs.setCurrentWidget(self.ai_panel)
            self.right_tabs.removeTab(idx)

    def _open_host_join_dialog(self, tab_index: int = 0) -> None:
        dlg = HostJoinDialog(self, initial_tab=tab_index, manager=self._team_manager)
        dlg.session_changed.connect(
            lambda: self._apply_team_ui_state(self._team_manager.state.mode.value, "")
        )
        dlg.exec()

    def _open_lobby_dialog(self) -> None:
        if self._team_manager.state.mode != TeamConnectionMode.HOSTING:
            return
        dlg = LobbyDialog(self, manager=self._team_manager)
        dlg.exec()
        self._apply_team_ui_state(self._team_manager.state.mode.value, "")

    def _on_leave_or_stop_team(self) -> None:
        self._follow.unfollow()
        self._team_manager.shutdown_session()
        self._apply_team_ui_state(TeamConnectionMode.OFFLINE.value, "")

    def _toggle_team_members_panel(self) -> None:
        self.team_members_panel.setVisible(not self.team_members_panel.isVisible())

    def _toggle_team_chat_sidebar(self) -> None:
        if not self._team_manager.state.is_active:
            self.statusBar().showMessage(
                "Team Chat is available only in a team session — host or join a team first.",
                4000,
            )
            return
        if not getattr(self, "_kb_focus_mode", False):
            self.right_tabs.setVisible(True)
        if self.right_tabs.indexOf(self.team_chat_sidebar) < 0:
            idx = self.right_tabs.addTab(self.team_chat_sidebar, "Team Chat")
            set_tab_icon(self.right_tabs, idx, "message-circle", "teal", 16)
        self.right_tabs.setCurrentWidget(self.team_chat_sidebar)

    def _toggle_team_voice_panel(self) -> None:
        if not self._team_manager.state.is_active:
            self.statusBar().showMessage(
                "Voice & Video is available only in a team session — host or join a team first.",
                4000,
            )
            return
        if not getattr(self, "_kb_focus_mode", False):
            self.right_tabs.setVisible(True)
        if self.right_tabs.indexOf(self.team_voice_panel) < 0:
            idx = self.right_tabs.addTab(self.team_voice_panel, "Voice")
            set_tab_icon(self.right_tabs, idx, "phone", "teal", 16)
        self.right_tabs.setCurrentWidget(self.team_voice_panel)
        try:
            self.team_voice_panel.refresh()
            get_media_service().request_sync()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to open voice panel")

    def _navigate_for_follow(self, rel_path: str, line: int, col: int) -> None:
        base = (
            self._workspace.root
            if (self._workspace.is_open and self._workspace.root)
            else USER_DATA_ROOT
        )
        target = (Path(base) / rel_path).resolve()
        if target.exists() and target.is_file():
            self._open_editor_for_path(target)
            ed = self._current_editor()
            if ed and ed.file_path.resolve() == target:
                ed.jump_to_line_col(line, col)

    def _set_ai_client_everywhere(self, client) -> None:
        self.ai_panel.set_client(client)
        for assist in self._inline_assists.values():
            assist.set_client(client)

    def _apply_ai_backend_config(self) -> None:
        """Apply the configured model server (external URL or local model)."""
        try:
            from ai.client import (
                external_server_settings,
                model_server_label,
            )
            from ai.server_manager import get_server

            url, api_key = external_server_settings(self._config)
        except Exception:  # noqa: BLE001
            logger.exception("Could not read model server settings")
            return

        if url:
            # External OpenAI-compatible server: never start the local
            # llama-server; point every AI client at the configured URL.
            try:
                srv = get_server()
                if srv.is_running:
                    srv.stop()
            except Exception:  # noqa: BLE001
                logger.debug("Could not stop local server for external mode", exc_info=True)
            self._external_ai_active = True
            self._external_ai_url = url
            self._local_ai_available = False
            self._local_ai_model = ""
            self._ai_client = LlamaClient(url, api_key=api_key)
            label = model_server_label(url)
            self.status_model.setText(f"Model: External — {label}")
            self.status_model.setToolTip(f"{url} (external OpenAI-compatible server)")
            self._set_ai_client_everywhere(self._ai_client)
            self.ai_panel.set_model_source_text(
                f"External — {label}", active=True, using_host=False
            )
            self._refresh_ai_share_ui()
            return

        if not self._external_ai_active:
            return
        # External URL was cleared: fall back to the local bundled model.
        self._external_ai_active = False
        self._external_ai_url = ""
        local_client = None
        try:
            srv = get_server()
            port = srv.port if srv.is_running else 0
            if port:
                params = getattr(srv, "_params", None)
                local_client = LlamaClient(
                    f"http://127.0.0.1:{port}",
                    api_key=str(getattr(params, "api_key", "") or ""),
                )
                self._local_ai_model = (
                    Path(str(srv.model_path)).stem if getattr(srv, "model_path", None) else "Local model"
                )
                self._local_ai_available = True
        except Exception:  # noqa: BLE001
            local_client = None
        self._ai_client = local_client
        if local_client is not None:
            self.status_model.setText(f"Model: {self._local_ai_model}")
            self.status_model.setToolTip("")
            self._set_ai_client_everywhere(local_client)
            self.ai_panel.set_model_active(True, self._local_ai_model)
        else:
            self._local_ai_available = False
            self._local_ai_model = ""
            self.status_model.setText("Model: not loaded")
            self.status_model.setToolTip("")
            self.ai_panel.set_model_active(False, "")
            self._set_ai_client_everywhere(None)
        self._refresh_ai_share_ui()

    def _poll_model_load_progress(self) -> None:
        """Mirror the live model-load size/offload state into the main window."""
        try:
            from ai.load_progress import get_load_tracker, short_status, tooltip_text

            snap = get_load_tracker().snapshot()
        except Exception:  # noqa: BLE001
            return
        if snap.active:
            text = short_status(snap)
            tip = tooltip_text(snap)
            self._load_status_shown = True
            if text != self._last_load_status_text:
                self._last_load_status_text = text
                self.status_model.setText(f"Model: loading {snap.model_name}…")
                self.status_model.setToolTip(tip)
                self.ai_panel.status_label.setText(text)
                self.ai_panel.status_label.setToolTip(tip)
                self.statusBar().showMessage(text)
            return
        if self._load_status_shown:
            self._load_status_shown = False
            last = self._last_load_status_text
            self._last_load_status_text = ""
            if last and self.ai_panel.status_label.text() == last:
                self.ai_panel.status_label.setText("")
            self.ai_panel.status_label.setToolTip("")
            if last and self.statusBar().currentMessage() == last:
                self.statusBar().clearMessage()
            self.status_model.setToolTip("")
            if self._remote_ai_client is not None and self._ai_share.remote_active:
                return
            if self._local_ai_available and self._ai_client is not None:
                self.status_model.setText(f"Model: {self._local_ai_model}")
            else:
                self.status_model.setText("Model: not loaded")

    def _on_model_loaded(self, event) -> None:
        try:
            from ai.client import external_server_settings

            if self._external_ai_active or external_server_settings(self._config)[0]:
                self._apply_ai_backend_config()
                return
        except Exception:  # noqa: BLE001
            pass
        name = event.payload.get("model_name", "unknown")
        self._local_ai_model = Path(name).stem
        self._local_ai_available = True
        try:
            from ai.server_manager import get_server

            srv = get_server()
            port = srv.port
            if port:
                api_key = str(getattr(getattr(srv, "_params", None), "api_key", "") or "")
                self._ai_client = LlamaClient(f"http://127.0.0.1:{port}", api_key=api_key)
                logger.info("AI client connected to port %s", port)
            else:
                self._ai_client = None
        except Exception:  # noqa: BLE001
            self._ai_client = None
            logger.exception("Failed to connect AI client")

        context_warning = ""
        try:
            context_warning = str(event.payload.get("context_warning") or "")
        except Exception:  # noqa: BLE001
            context_warning = ""
        if not context_warning:
            try:
                from ai.server_manager import get_server

                context_warning = str(getattr(get_server(), "context_warning", "") or "")
            except Exception:  # noqa: BLE001
                context_warning = ""
        if context_warning:
            logger.warning("Model context warning: %s", context_warning)
            self.statusBar().showMessage(f"⚠ {context_warning}", 12000)
        # While the host's shared model is active on a client, keep using it;
        # otherwise switch the panel to the local model that just loaded.
        if not self._ai_share.remote_active:
            self.status_model.setText(f"Model: {self._local_ai_model}")
            self.ai_panel.set_model_active(True, self._local_ai_model)
            self._set_ai_client_everywhere(self._ai_client)
        self._refresh_ai_share_ui()
        try:
            self._ai_share.refresh_after_model_change()
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh AI sharing state", exc_info=True)

    def _on_model_unloaded(self, event) -> None:
        if self._external_ai_active:
            self._refresh_ai_share_ui()
            return
        self._ai_client = None
        self._local_ai_available = False
        self._local_ai_model = ""
        if self._ai_share.remote_active:
            # Keep the host-shared model active; just update share controls.
            self._refresh_ai_share_ui()
            return
        self._remote_ai_client = None
        self.status_model.setText("Model: not loaded")
        self.ai_panel.set_model_active(False, "")
        self._set_ai_client_everywhere(None)
        self._refresh_ai_share_ui()
        try:
            self._ai_share.refresh_after_model_change()
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh AI sharing state", exc_info=True)

    # ── host-shared local AI ─────────────────────────────────────────────
    def _refresh_ai_share_ui(self) -> None:
        state = self._team_manager.state
        hosting = bool(getattr(state, "is_active", False)) and (
            state.mode == TeamConnectionMode.HOSTING
        )
        try:
            self.ai_panel.set_host_share_available(
                hosting, self._ai_share.host_enabled if hosting else False
            )
        except RuntimeError:
            pass

    def _on_host_ai_share_toggled(self, checked: bool) -> None:
        if checked:
            ok, error = self._ai_share.enable_sharing()
            if not ok:
                self.ai_panel.set_share_state(False)
                self.statusBar().showMessage(error or "Could not share the AI model.", 5000)
                QMessageBox.information(
                    self,
                    "Share AI",
                    error or "Could not share the local model with the team.",
                )
                return
            self.statusBar().showMessage(
                "Your local AI model is now shared with the team.", 4000
            )
        else:
            self._ai_share.disable_sharing()
            self.statusBar().showMessage("Stopped sharing your AI model.", 4000)
        self._refresh_ai_share_ui()

    def _on_ai_share_changed(self, payload: dict) -> None:
        enabled = bool(payload.get("enabled", False))
        remote = bool(payload.get("remote", False))
        url = str(payload.get("url") or "").strip().rstrip("/")
        model = str(payload.get("model") or "Host model")

        if remote:
            if enabled and url:
                token = str(payload.get("token") or self._ai_share.remote_token or "")
                self._remote_ai_client = LlamaClient(url, api_key=token)
                self.status_model.setText(f"Model: {model} (shared by host)")
                self.ai_panel.set_model_source_text(
                    f"{model} (host)", active=True, using_host=True
                )
                self._set_ai_client_everywhere(self._remote_ai_client)
                self.statusBar().showMessage(
                    f"Host shared their AI model: {model}", 4000
                )
            else:
                self._remote_ai_client = None
                if self._external_ai_active:
                    self._apply_ai_backend_config()
                elif self._local_ai_available and self._ai_client is not None:
                    self.status_model.setText(f"Model: {self._local_ai_model}")
                    self.ai_panel.set_model_active(True, self._local_ai_model)
                    self._set_ai_client_everywhere(self._ai_client)
                else:
                    self.status_model.setText("Model: not loaded")
                    self.ai_panel.set_model_active(False, "")
                    self._set_ai_client_everywhere(None)
                if payload.get("host_id"):
                    self.statusBar().showMessage(
                        "The host is no longer sharing their AI model.", 4000
                    )
        else:
            self.ai_panel.set_share_state(enabled)
            if self._ai_share.remote_active:
                return
            if self._local_ai_available:
                self.ai_panel.set_model_active(
                    True,
                    f"{self._local_ai_model} (shared)"
                    if enabled
                    else self._local_ai_model,
                )
        self._refresh_ai_share_ui()

    def _on_project_opened(self, event) -> None:
        path = event.payload.get("path", "")
        self.status_project.setText(f"Project: {Path(path).name}")
        self.file_tree.set_root(path)
        get_context().set_project_root(path)
        self._reset_project_index(Path(path) if path else None)
        self._sync_context()
        if self._pm_window is not None:
            self._pm_window.set_workspace(path, select_linked=True)
        self._update_pm_status()

    def _on_file_created_event(self, event) -> None:
        self._update_index_path(event.payload.get("path"))

    def _on_file_modified_event(self, event) -> None:
        moved_from = event.payload.get("moved_from")
        new_path = event.payload.get("path")
        if moved_from and new_path:
            old_p, new_p = Path(moved_from), Path(new_path)
            for i in range(self.editor_tabs.count()):
                ed = self.editor_tabs.widget(i)
                if isinstance(ed, EditorWidget) and ed.file_path == old_p:
                    ed.file_path = new_p
                    self._update_tab_title(ed)
            self._update_index_path(new_path, old_path=moved_from)
            self._sync_context()
        elif new_path:
            self._update_index_path(new_path)

    def _on_file_deleted_event(self, event) -> None:
        deleted = event.payload.get("path")
        if not deleted:
            return
        del_p = Path(deleted)
        for i in range(self.editor_tabs.count() - 1, -1, -1):
            ed = self.editor_tabs.widget(i)
            if isinstance(ed, EditorWidget) and ed.file_path == del_p:
                self._cleanup_editor_helpers(ed)
                self.editor_tabs.removeTab(i)
        self._update_index_path(deleted, removed=True)
        self._sync_context()

    def _on_run_output(self, event) -> None:
        text = event.payload.get("text", "")
        if "Traceback (most recent call last):" in text or "Error:" in text:
            get_context().add_error(text.strip())
            self._sync_context()

    # ── live IDE context sync ────────────────────────────────────────────
    def _sync_context(self) -> None:
        ctx = get_context()
        tabs: list[str] = []
        for i in range(self.editor_tabs.count()):
            w = self.editor_tabs.widget(i)
            if isinstance(w, EditorWidget):
                tabs.append(str(w.file_path))
        ctx.set_open_tabs(tabs)

        editor = self._current_editor()
        if editor:
            ctx.set_active_file(str(editor.file_path), editor.toPlainText())
            sel = editor.selected_text()
            ctx.set_selection(sel)
            sel_lines = len(sel.splitlines()) if sel else 0
        else:
            ctx.set_active_file("", "")
            ctx.set_selection("")
            sel_lines = 0

        self.ai_panel.update_context({
            "active_file": str(editor.file_path) if editor else "",
            "open_tabs": len(tabs),
            "selection_lines": sel_lines,
            "recent_errors": len(ctx.snapshot().recent_errors),
        })

    # ── window state ─────────────────────────────────────────────────────
    def _toggle_fullscreen(self) -> None:
        """Toggle borderless full screen (F11), restoring the previous state."""
        if self.isFullScreen():
            if self._was_maximized_before_fullscreen:
                self.showMaximized()
            else:
                self.showNormal()
            return
        self._was_maximized_before_fullscreen = self.isMaximized()
        self.showFullScreen()

    def _restore_window_state(self) -> None:
        try:
            geom = self._config.get("window_geometry")
            if geom:
                self.restoreGeometry(QByteArray.fromBase64(geom.encode()))
            state = self._config.get("window_state")
            if state:
                self.restoreState(QByteArray.fromBase64(state.encode()))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to restore window state")

    def _save_window_state(self) -> None:
        try:
            geom = bytes(self.saveGeometry().toBase64()).decode()
            state = bytes(self.saveState().toBase64()).decode()
            self._config.update({"window_geometry": geom, "window_state": state})
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save window state")

    def closeEvent(self, event) -> None:
        controller = getattr(self, "touch_controller", None)
        if controller is not None:
            # Shut the keyboard down first: this also exits the code-only
            # focus mode and restores hidden panels before the window layout
            # is persisted.
            controller.shutdown()
        try:
            self.command_palette.dismiss()
        except Exception:  # noqa: BLE001
            pass
        pm_window = getattr(self, "_pm_window", None)
        if pm_window is not None:
            try:
                pm_window.close()
            except Exception:  # noqa: BLE001
                logger.exception("Failed to close Project Manager window")
        index_worker = getattr(self, "_project_index_worker", None)
        if index_worker is not None and index_worker.isRunning():
            index_worker.requestInterruption()
            index_worker.wait(1500)
            self._project_index_worker = None
        self._save_window_state()
        try:
            self._follow.unfollow()
            self._team_manager.shutdown_session()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.team_voice_panel.detach()
            get_media_service().shutdown()
        except Exception:  # noqa: BLE001
            pass
        self.terminal.shutdown()
        try:
            from ai.server_manager import get_server

            get_server().stop()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)

    # ── command palette (Ctrl+K) ─────────────────────────────────────────
    def _build_command_palette(self) -> None:
        self.command_palette = CommandPalette(
            self,
            commands_provider=self._palette_commands,
            files_provider=self._palette_files,
            symbols_provider=self._palette_symbols,
            root_provider=self._palette_root,
            open_file=self._palette_open_file,
            open_symbol=self._palette_open_symbol,
            line_jump=self._palette_line_jump,
            recent_provider=self._palette_recent,
            record_usage=self._palette_record_usage,
        )
        self.command_palette.entry_triggered.connect(self._run_palette_entry)

    def _open_command_palette(self, prefix: str = "") -> None:
        try:
            self._ensure_project_index()
            self.command_palette.open_palette(prefix)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to open command palette")

    def _palette_root(self) -> Optional[Path]:
        return self._workspace.root if self._workspace.is_open else None

    def _palette_files(self):
        return self._project_index.files

    def _palette_symbols(self):
        return self._project_index.symbols

    def _palette_recent(self) -> list[str]:
        try:
            raw = self._config.get("command_palette_recent") or []
            return [str(x) for x in raw if isinstance(x, str)][:12]
        except Exception:  # noqa: BLE001
            return []

    def _palette_record_usage(self, key: str) -> None:
        if not key:
            return
        recent = self._palette_recent()
        if key in recent:
            recent.remove(key)
        recent.insert(0, key)
        try:
            self._config.set("command_palette_recent", recent[:12])
        except Exception:  # noqa: BLE001
            logger.debug("Could not persist command palette recency", exc_info=True)

    def _palette_open_file(self, rel_path: str) -> None:
        root = self._palette_root()
        if root is None:
            return
        path = Path(root) / rel_path
        if not path.exists():
            self.statusBar().showMessage(f"File no longer exists: {rel_path}", 4000)
            return
        self._open_editor_for_path(path)

    def _palette_open_symbol(self, symbol: SymbolEntry) -> None:
        root = self._palette_root()
        if root is None:
            return
        path = Path(root) / symbol.rel_path
        if not path.exists():
            self.statusBar().showMessage(
                f"File no longer exists: {symbol.rel_path}", 4000
            )
            return
        self._open_editor_for_path(path)
        ed = self._current_editor()
        if ed is not None and self._same_file_path(ed.file_path, path):
            ed.jump_to_line_col(symbol.line, symbol.col)
            ed.setFocus()

    def _palette_line_jump(self, line: int) -> None:
        ed = self._current_editor()
        if ed is None:
            self.statusBar().showMessage(
                "Open a file first to jump to a line.", 3500
            )
            return
        ed.jump_to_line_col(int(line), 1)
        ed.setFocus()
        self.statusBar().showMessage(f"Jumped to line {int(line)}", 2500)

    def _run_palette_entry(self, entry: PaletteEntry) -> None:
        if entry is None or not entry.enabled or entry.on_run is None:
            return
        try:
            entry.on_run()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Command palette action failed: %s", entry.key)
            self.statusBar().showMessage(f"Command failed: {exc}", 5000)

    def _select_editor_tab(self, index: int) -> None:
        if 0 <= index < self.editor_tabs.count():
            self.editor_tabs.setCurrentIndex(index)
            ed = self._current_editor()
            if ed is not None:
                ed.setFocus()

    @staticmethod
    def _same_file_path(a, b) -> bool:
        if not a or not b:
            return False
        try:
            return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(
                os.path.abspath(str(b))
            )
        except Exception:  # noqa: BLE001
            return False

    # ── project index lifecycle (used by the palette) ────────────────────
    def _reset_project_index(self, root: Optional[Path]) -> None:
        self._project_index = ProjectIndex(root=root)
        self._project_index_loaded_at = 0.0
        worker = self._project_index_worker
        if worker is not None and worker.isRunning():
            self._index_refresh_pending = True
        try:
            if self.command_palette.isVisible():
                self.command_palette.notify_sources_changed()
        except Exception:  # noqa: BLE001
            pass

    def _update_index_path(
        self,
        path: Optional[str],
        *,
        removed: bool = False,
        old_path: Optional[str] = None,
    ) -> None:
        if not path or self._palette_root() is None or not self._project_index.scanned:
            return
        try:
            if old_path:
                self._project_index.remove_file(old_path)
            if removed:
                self._project_index.remove_file(path)
            else:
                self._project_index.refresh_file(path)
            if self.command_palette.isVisible():
                self.command_palette.notify_sources_changed()
        except Exception:  # noqa: BLE001
            logger.debug("Could not update project index for %s", path, exc_info=True)

    def _ensure_project_index(self, force: bool = False) -> None:
        root = self._palette_root()
        if root is None:
            return
        root = Path(root).resolve()
        now = time.monotonic()
        if (
            not force
            and self._project_index.root == root
            and self._project_index.scanned
            and (now - self._project_index_loaded_at) < 30.0
        ):
            return
        worker = self._project_index_worker
        if worker is not None and worker.isRunning():
            if worker.root == root and not force:
                return
            self._index_refresh_pending = True
            return
        self._start_project_index_worker(root)

    def _start_project_index_worker(self, root: Path) -> None:
        worker = ProjectIndexWorker(root, parent=self)
        worker.indexed.connect(self._on_project_index_ready)
        worker.finished.connect(self._on_project_index_worker_finished)
        self._project_index_worker = worker
        worker.start()

    def _on_project_index_ready(self, index) -> None:
        root = self._palette_root()
        if root is None or index is None or index.root != Path(root).resolve():
            return
        self._project_index = index
        self._project_index_loaded_at = time.monotonic()
        try:
            if self.command_palette.isVisible():
                self.command_palette.notify_sources_changed()
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh palette after indexing", exc_info=True)

    def _on_project_index_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._project_index_worker:
            self._project_index_worker = None
        if isinstance(worker, ProjectIndexWorker):
            worker.deleteLater()
        if self._index_refresh_pending:
            self._index_refresh_pending = False
            QTimer.singleShot(0, lambda: self._ensure_project_index(force=True))

    def _palette_commands(self) -> list[PaletteEntry]:
        entries: list[PaletteEntry] = []
        seen: set[str] = set()

        def add(entry: PaletteEntry) -> None:
            if not entry.key or entry.key in seen:
                return
            seen.add(entry.key)
            entries.append(entry)

        # 1) Every menu action (the palette stays in sync with the menus)
        palette_action = getattr(self, "command_palette_action", None)
        for top in self.menuBar().actions():
            menu = top.menu()
            if menu is None:
                continue
            category = _clean_menu_text(top.text())
            for act in menu.actions():
                if act.isSeparator() or act.menu() is not None:
                    continue
                if palette_action is not None and act is palette_action:
                    continue
                title = _clean_menu_text(act.text())
                if not title:
                    continue
                shortcut = ""
                seq = act.shortcut()
                if not seq.isEmpty():
                    shortcut = seq.toString(QKeySequence.SequenceFormat.NativeText)
                subtitle = ""
                if act.isCheckable():
                    subtitle = "Currently on" if act.isChecked() else "Currently off"
                icon = act.icon() if not act.icon().isNull() else None
                extra = _palette_extra_keywords(title)
                add(
                    PaletteEntry(
                        key=f"cmd:{_palette_slug(category)}:{_palette_slug(title)}",
                        title=title,
                        subtitle=subtitle,
                        category=category,
                        kind="command",
                        icon=icon,
                        shortcut=shortcut,
                        enabled=act.isEnabled(),
                        keywords=f"{category} {extra}".strip(),
                        payload=act,
                        on_run=act.trigger,
                    )
                )

        # 2) Open editor tabs
        root = self._palette_root()
        for i in range(self.editor_tabs.count()):
            widget = self.editor_tabs.widget(i)
            raw_title = self.editor_tabs.tabText(i) or f"Tab {i + 1}"
            title = raw_title.replace("●", "").strip() or f"Tab {i + 1}"
            subtitle = ""
            if isinstance(widget, EditorWidget):
                try:
                    subtitle = (
                        widget.file_path.relative_to(root).as_posix()
                        if root
                        else str(widget.file_path)
                    )
                except Exception:  # noqa: BLE001
                    subtitle = str(widget.file_path)
            icon = self.editor_tabs.tabIcon(i)
            key = f"tab:{subtitle}" if subtitle else f"tab:{i}:{title}"
            add(
                PaletteEntry(
                    key=key,
                    title=f"Switch to {title}",
                    subtitle=subtitle or "Open editor tab",
                    category="Tabs",
                    kind="tab",
                    icon=icon if not icon.isNull() else None,
                    keywords=f"tab open editor switch {title}",
                    on_run=lambda idx=i: self._select_editor_tab(idx),
                )
            )

        # 3) Team Voice controls & rooms, 4) AI models, 5) recent projects,
        # 6) quick theme switching
        self._add_palette_voice_entries(add)
        self._add_palette_model_entries(add)
        self._add_palette_recent_projects(add)
        self._add_palette_theme_entries(add)
        return entries

    def _add_palette_voice_entries(self, add) -> None:
        if not self._team_manager.state.is_active:
            return
        try:
            svc = get_media_service()
            in_call = bool(svc.in_call)
            snap = svc.local_snapshot()
            rooms = svc.rooms()
        except Exception:  # noqa: BLE001
            logger.debug("Could not read voice state for palette", exc_info=True)
            return

        def show(msg: str, timeout: int = 3500) -> None:
            self.statusBar().showMessage(str(msg or ""), timeout)

        if in_call:
            room_name = room_display_name(snap.room_id)
            context_sub = f"In room: {room_name}"

            muted = bool(snap.mic_muted)

            def _set_mic(target_muted: bool = not muted) -> None:
                ok = svc.set_mic_muted(target_muted)
                if ok:
                    show("Microphone muted." if target_muted else "Microphone unmuted.")
                else:
                    show(svc.last_notice or "Could not change microphone state.", 4500)

            add(
                PaletteEntry(
                    key="voice:mic",
                    title="Voice: Unmute Microphone" if muted else "Voice: Mute Microphone",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="mic" if muted else "mic-off",
                    icon_color="teal",
                    keywords="voice mic microphone mute unmute ptt push to talk audio",
                    on_run=_set_mic,
                )
            )

            deafened = bool(snap.deafened)

            def _toggle_deafen(target_deafened: bool = not deafened) -> None:
                svc.set_deafened(target_deafened)
                show(
                    "Deafened — incoming audio muted."
                    if target_deafened
                    else "Undeafened — incoming audio restored."
                )

            add(
                PaletteEntry(
                    key="voice:deafen",
                    title=(
                        "Voice: Undeafen (restore incoming audio)"
                        if deafened
                        else "Voice: Deafen (mute incoming audio)"
                    ),
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="headphones",
                    icon_color="teal",
                    keywords="voice deafen undeafen headphones mute audio",
                    on_run=_toggle_deafen,
                )
            )

            hand = bool(snap.hand_raised)

            def _toggle_hand(target_raised: bool = not hand) -> None:
                svc.set_hand_raised(target_raised)
                show("Hand raised." if target_raised else "Hand lowered.")

            add(
                PaletteEntry(
                    key="voice:hand",
                    title="Voice: Lower Hand" if hand else "Voice: Raise Hand",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="hand",
                    icon_color="warn" if hand else "teal",
                    keywords="voice hand raise lower question",
                    on_run=_toggle_hand,
                )
            )

            cam_on = snap.video_source == VIDEO_STREAM_CAMERA

            def _toggle_camera() -> None:
                ok, msg = svc.toggle_camera()
                show(msg or ("Camera off." if cam_on else "Camera on."), 4500)

            add(
                PaletteEntry(
                    key="voice:camera",
                    title="Voice: Turn Camera Off" if cam_on else "Voice: Turn Camera On",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="video",
                    icon_color="danger" if cam_on else "teal",
                    keywords="voice camera video webcam video call stream",
                    on_run=_toggle_camera,
                )
            )

            screen_on = snap.video_source == VIDEO_STREAM_SCREEN

            def _toggle_screen() -> None:
                ok, msg = svc.toggle_screen()
                show(msg or ("Screen sharing stopped." if screen_on else "Screen sharing started."), 4500)

            add(
                PaletteEntry(
                    key="voice:screen",
                    title="Voice: Stop Screen Sharing" if screen_on else "Voice: Share Screen",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="monitor",
                    icon_color="danger" if screen_on else "teal",
                    keywords="voice screen share presentation desktop monitor",
                    on_run=_toggle_screen,
                )
            )

            ptt_on = bool(svc.ptt_mode)

            def _toggle_ptt(target: bool = not ptt_on) -> None:
                svc.set_ptt_mode(target)
                show("Push-to-talk enabled — hold to talk." if target else "Push-to-talk disabled.")

            add(
                PaletteEntry(
                    key="voice:ptt",
                    title="Voice: Disable Push-to-Talk" if ptt_on else "Voice: Enable Push-to-Talk",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="radio",
                    icon_color="teal",
                    keywords="voice ptt push to talk hold transmit",
                    on_run=_toggle_ptt,
                )
            )

            gate_on = bool(svc.noise_gate_enabled)

            def _toggle_gate(target: bool = not gate_on) -> None:
                svc.set_noise_gate(target)
                show("Noise gate enabled." if target else "Noise gate disabled.")

            add(
                PaletteEntry(
                    key="voice:noise-gate",
                    title="Voice: Disable Noise Gate" if gate_on else "Voice: Enable Noise Gate",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="feather",
                    icon_color="teal",
                    keywords="voice noise gate background filter suppression",
                    on_run=_toggle_gate,
                )
            )

            def _leave_voice() -> None:
                svc.leave_room()
                show("Left voice room.")

            add(
                PaletteEntry(
                    key="voice:leave",
                    title="Voice: Leave Voice Room",
                    subtitle=context_sub,
                    category="Voice",
                    icon_name="phone",
                    icon_color="danger",
                    keywords="voice leave hangup disconnect exit call",
                    on_run=_leave_voice,
                )
            )

        for room in rooms:
            if in_call and room.room_id == snap.room_id:
                continue
            label = room_display_name(room.room_id)
            title = (
                f"Voice: Switch to Room “{label}”"
                if in_call
                else f"Voice: Join Room “{label}”"
            )
            subtitle = (
                f"{room.participant_count} participant(s)"
                if room.participant_count
                else "empty room"
            )

            def _join(room_id: str = room.room_id) -> None:
                ok, msg = svc.join_room(room_id)
                if ok and self._team_manager.state.is_active:
                    self._toggle_team_voice_panel()
                show(msg or "Joined voice room.", 4500)

            add(
                PaletteEntry(
                    key=f"voice:join:{room.room_id}",
                    title=title,
                    subtitle=subtitle,
                    category="Voice",
                    icon_name="phone",
                    icon_color="teal",
                    keywords=f"voice call audio room {room.room_id} join switch",
                    on_run=_join,
                )
            )

    def _add_palette_model_entries(self, add) -> None:
        records = []
        try:
            from ai.model_library import resolve_models_dir, scan_models

            lib = resolve_models_dir(self._config)
            try:
                lib_mtime = lib.stat().st_mtime
            except OSError:
                lib_mtime = 0.0
            now = time.monotonic()
            cache = self._palette_model_cache
            if (
                cache is not None
                and cache[0] == str(lib)
                and cache[1] == lib_mtime
                and (now - cache[3]) < 20.0
            ):
                records = cache[2]
            else:
                records = scan_models(lib)
                self._palette_model_cache = (str(lib), lib_mtime, records, now)
        except Exception:  # noqa: BLE001
            logger.debug("Could not scan models for palette", exc_info=True)

        active = str(self._config.get("active_model") or "")
        if active:
            add(
                PaletteEntry(
                    key="model:unload",
                    title="Model: Unload Current Model",
                    subtitle=Path(active).name,
                    category="AI Models",
                    icon_name="box",
                    icon_color="danger",
                    keywords="model unload stop llm free memory ai",
                    on_run=self._palette_unload_model,
                )
            )
        for rec in records[:30]:
            is_active = bool(active) and self._same_file_path(active, rec.path)
            stem = Path(rec.name).stem
            size_txt = (
                f"{rec.size_gb:.1f} GB"
                if rec.size_gb >= 1.0
                else f"{rec.size_mb:.0f} MB"
            )
            subtitle = ("Current model · " if is_active else "") + size_txt

            def _switch(record=rec, current=is_active) -> None:
                self._palette_load_model(record, already_active=current)

            add(
                PaletteEntry(
                    key=f"model:load:{os.path.normcase(str(rec.path))}",
                    title=f"Model: Switch to {stem}",
                    subtitle=subtitle,
                    category="AI Models",
                    icon_name="cpu",
                    icon_color="purple",
                    keywords=f"model llm ai gguf load switch {stem} {rec.architecture or ''} {rec.quant or ''}",
                    on_run=_switch,
                )
            )

    def _add_palette_recent_projects(self, add) -> None:
        root = self._palette_root()
        try:
            recent = self._workspace.recent()
        except Exception:  # noqa: BLE001
            recent = []
        count = 0
        for raw in recent:
            if count >= 8:
                break
            p = Path(raw)
            try:
                if not p.is_dir():
                    continue
            except OSError:
                continue
            if root is not None and self._same_file_path(p, root):
                continue
            label = p.name or str(p)

            def _open(path: Path = p) -> None:
                if self._workspace.open(path):
                    self.statusBar().showMessage(f"Opened project: {path.name}", 3500)
                else:
                    self.statusBar().showMessage(f"Could not open project: {path}", 5000)

            add(
                PaletteEntry(
                    key=f"project:{os.path.normcase(str(p))}",
                    title=f"Open Project: {label}",
                    subtitle=str(p),
                    category="Recent Projects",
                    icon_name="folder-open",
                    icon_color="accent",
                    keywords=f"recent project workspace folder open {label}",
                    on_run=_open,
                )
            )
            count += 1

    def _add_palette_theme_entries(self, add) -> None:
        """Quick theme switching & cycling straight from the command palette."""
        try:
            from ui.theme_manager import THEME_ORDER, THEMES, active_theme_choice

            current = active_theme_choice()
        except Exception:  # noqa: BLE001
            logger.debug("Could not read theme registry for palette", exc_info=True)
            return
        for key in THEME_ORDER:
            theme = THEMES.get(key)
            if theme is None:
                continue
            add(
                PaletteEntry(
                    key=f"theme:{key}",
                    title=f"Theme: {theme.name}",
                    subtitle="Current theme" if key == current else theme.tagline,
                    category="Appearance",
                    icon_name="check" if key == current else "palette",
                    icon_color="accent" if key == current else ("pink" if theme.is_light else "purple"),
                    keywords=(
                        f"theme appearance color colour ui look {theme.key} "
                        f"{'light' if theme.is_light else 'dark'} {theme.tagline}"
                    ),
                    on_run=lambda k=key: self._palette_apply_theme(k),
                )
            )
        add(
            PaletteEntry(
                key="theme:cycle",
                title="Theme: Cycle to Next Theme",
                subtitle="Rotate through all built-in themes",
                category="Appearance",
                icon_name="refresh",
                icon_color="teal",
                keywords="theme appearance cycle next rotate switch ui look",
                on_run=self._palette_cycle_theme,
            )
        )

    def _palette_apply_theme(self, key: str) -> None:
        """Apply and persist a theme picked from the command palette."""
        from ui.theme_manager import THEMES, apply_theme

        if key not in THEMES:
            return
        cfg = self._config
        cfg.set("theme", key)
        app = QApplication.instance()
        if app is not None:
            apply_theme(
                app,
                key,
                touch=cfg.get_bool("touch_mode"),
                accent=cfg.get("ui_accent", ""),
                density=cfg.get("ui_density", "comfortable"),
                radius=cfg.get_int("ui_radius", 6),
                ui_font_size=cfg.get_int("ui_font_size", 13),
            )
        self._apply_runtime_settings()
        self.statusBar().showMessage(f"Theme: {THEMES[key].name}", 3000)

    def _palette_cycle_theme(self) -> None:
        from ui.theme_manager import THEME_ORDER, active_theme_choice

        current = active_theme_choice()
        try:
            index = THEME_ORDER.index(current)
        except ValueError:
            index = -1
        self._palette_apply_theme(THEME_ORDER[(index + 1) % len(THEME_ORDER)])

    def _palette_load_model(self, rec, already_active: bool = False) -> None:
        try:
            from ai.client import external_server_settings

            if external_server_settings(self._config)[0]:
                self.statusBar().showMessage(
                    "External model server is configured — local model loading is disabled.",
                    5000,
                )
                return
        except Exception:  # noqa: BLE001
            pass
        if already_active or self._same_file_path(self._config.get("active_model"), rec.path):
            self.statusBar().showMessage(
                f"{Path(rec.name).stem} is already loaded.", 3500
            )
            return
        worker = self._palette_model_worker
        if worker is not None and worker.isRunning():
            self.statusBar().showMessage(
                "A model is already loading — please wait.", 4000
            )
            return
        try:
            from ai.hardware import detect_hardware
            from ai.optimizer import is_model_feasible
            from ui.widgets.model_manager import ModelLoadWorker

            hw = detect_hardware()
            feasible, reason = is_model_feasible(rec.path, hw)
            if not feasible:
                self.statusBar().showMessage(
                    f"Cannot load {Path(rec.name).stem}: {reason}", 6000
                )
                return
            worker = ModelLoadWorker(rec.path, hw, parent=self)
            worker.loaded.connect(self._on_palette_model_loaded)
            worker.failed.connect(self._on_palette_model_failed)
            worker.finished.connect(self._on_palette_model_worker_finished)
            self._palette_model_worker = worker
            self.ai_panel.status_label.setText(f"Loading model {Path(rec.name).stem}…")
            self.statusBar().showMessage(f"Loading model {rec.name}…", 5000)
            worker.start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not start model load from command palette")
            self.statusBar().showMessage(f"Could not load model: {exc}", 6000)

    def _on_palette_model_loaded(self, model_name: str, port: int) -> None:
        path = Path(model_name)
        payload = {"model_name": str(path), "port": port}
        try:
            from ai.server_manager import get_server

            srv = get_server()
            payload.update(
                {
                    "actual_n_ctx": int(getattr(srv, "actual_n_ctx", 0) or 0),
                    "requested_n_ctx": int(getattr(srv, "requested_n_ctx", 0) or 0),
                    "context_warning": str(getattr(srv, "context_warning", "") or ""),
                }
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self._config.set("active_model", str(path))
            get_bus().publish(
                EventTopic.MODEL_LOADED,
                payload,
                source="command_palette",
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not register model loaded from command palette")
        self.ai_panel.status_label.setText("")
        warning = str(payload.get("context_warning") or "")
        if warning:
            self.statusBar().showMessage(f"Model loaded: {path.stem} — ⚠ {warning}", 12000)
        else:
            self.statusBar().showMessage(
                f"Model loaded: {path.stem} (port {port})", 5000
            )
        self._palette_model_cache = None

    def _on_palette_model_failed(self, err: str) -> None:
        self.ai_panel.status_label.setText("")
        self.statusBar().showMessage("Failed to load model — see the error dialog.", 5000)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("Failed to load model")
        box.setText("llama-server could not start the selected model.")
        box.setInformativeText(
            "Review Model Manager → Load Settings and try again. "
            "Technical details are shown below."
        )
        box.setDetailedText(str(err))
        box.exec()

    def _on_palette_model_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._palette_model_worker:
            self._palette_model_worker = None
        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

    def _palette_unload_model(self) -> None:
        try:
            from ai.server_manager import get_server

            get_server().stop()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error stopping model server from palette")
            self.statusBar().showMessage(f"Unload failed: {exc}", 5000)
        try:
            self._config.set("active_model", None)
            get_bus().publish(EventTopic.MODEL_UNLOADED, {}, source="command_palette")
        except Exception:  # noqa: BLE001
            logger.exception("Error publishing model unloaded event")
        self.statusBar().showMessage("Model unloaded.", 2500)
        self._palette_model_cache = None

    # ── file & tab actions ───────────────────────────────────────────────
    def _cleanup_editor_helpers(self, editor: EditorWidget) -> None:
        assist = self._inline_assists.pop(editor, None)
        if assist:
            assist.shutdown()
        adapter = self._doc_adapters.pop(editor, None)
        if adapter:
            adapter.set_enabled(False)
        self._presence.notify_file_closed(editor.file_path)

    def _on_new_file(self) -> None:
        base_dir = self._workspace.root if self._workspace.root else USER_DATA_ROOT
        while True:
            candidate = Path(base_dir) / f"untitled_{self._untitled_counter}.py"
            self._untitled_counter += 1
            if not candidate.exists():
                break
        self._open_editor_for_path(candidate, create=True)

    def _on_open_file(self) -> None:
        start_dir = str(self._workspace.root) if self._workspace.root else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open File",
            start_dir,
            "Python Files (*.py *.pyw);;All Files (*)",
        )
        if path:
            self._open_editor_for_path(Path(path))

    def _open_workspace_path(self, path) -> bool:
        """Open *path* as the active workspace (shared by dialog & Project Manager)."""
        if not path:
            return False
        if self._workspace.open(path):
            from core.project import get_project_manager

            get_project_manager().load(path)
            return True
        return False

    def _on_open_folder(self) -> None:
        start_dir = str(self._workspace.root) if self._workspace.root else ""
        path = QFileDialog.getExistingDirectory(self, "Open Folder", start_dir)
        if path:
            self._open_workspace_path(path)

    def _refresh_editor_tab_icons(self) -> None:
        """Re-render editor tab icons with the active theme palette."""
        px = 20 if active_touch_mode() else 16
        self.editor_tabs.setIconSize(QSize(px, px))
        for i in range(self.editor_tabs.count()):
            editor = self.editor_tabs.widget(i)
            if isinstance(editor, EditorWidget):
                self.editor_tabs.setTabIcon(i, file_icon(editor.file_path, px))
            else:
                self.editor_tabs.setTabIcon(i, make_icon("file", None, 14))

    def _apply_theme_chrome(self) -> None:
        """Re-colour custom-painted main-window chrome for the active theme."""
        try:
            from ui.theme_manager import active_colors

            c = active_colors()
            if hasattr(self, "team_ribbon"):
                self.team_ribbon.setStyleSheet(
                    "QFrame#team_ribbon {"
                    f"  background-color: {c['bg']};"
                    f"  border-bottom: 1px solid {c['border']};"
                    "}"
                )
            if hasattr(self, "ribbon_status_lbl"):
                self.ribbon_status_lbl.setStyleSheet(
                    f"color: {c['success']}; font-weight: bold; font-size: 12px; background: transparent;"
                )
            if hasattr(self, "ribbon_follow_lbl"):
                self.ribbon_follow_lbl.setStyleSheet(
                    f"color: {c['pink']}; font-weight: bold; font-size: 11px; background: transparent;"
                )
        except Exception:  # noqa: BLE001
            logger.debug("Could not restyle main-window chrome", exc_info=True)

    def _apply_touch_ui(self) -> None:
        """Adjust chrome metrics for Touch Mode (called on every theme refresh)."""
        touch = active_touch_mode()
        self._apply_theme_chrome()
        if hasattr(self, "_toolbar"):
            self._toolbar.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextUnderIcon
                if touch
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )
            self._toolbar.setIconSize(QSize(24, 24) if touch else QSize(17, 17))
        if hasattr(self, "touch_mode_action"):
            self.touch_mode_action.blockSignals(True)
            self.touch_mode_action.setChecked(touch)
            self.touch_mode_action.blockSignals(False)
        if hasattr(self, "status_touch"):
            self.status_touch.setVisible(touch)
        self._refresh_editor_tab_icons()
        if hasattr(self, "file_tree"):
            px = 22 if touch else 16
            for pane in self.file_tree.panes():
                pane.tree.setIconSize(QSize(px, px))
                pane.tree.viewport().update()
        controller = getattr(self, "touch_controller", None)
        if controller is not None:
            controller.on_touch_mode_changed()

    def _on_touch_mode_action_toggled(self, checked: bool) -> None:
        """Quick toggle from View → Touch Mode (mirrors the Settings checkbox)."""
        try:
            self._config.set("touch_mode", bool(checked))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist touch_mode")
        set_touch_mode(QApplication.instance(), bool(checked))

    def _update_tab_title(self, editor: EditorWidget) -> None:
        idx = self.editor_tabs.indexOf(editor)
        if idx < 0:
            return
        name = editor.file_path.name if editor.file_path.exists() else f"{editor.file_path.name} (new)"
        if editor.is_modified:
            name = f"● {name}"
        self.editor_tabs.setTabText(idx, name)
        # Keep the tab icon in sync when the file is renamed/saved-as.
        self.editor_tabs.setTabIcon(idx, file_icon(editor.file_path, 20 if active_touch_mode() else 16))

    def _open_editor_for_path(self, path, create: bool = False) -> None:
        path = Path(path)

        for i in range(self.editor_tabs.count()):
            editor = self.editor_tabs.widget(i)
            if isinstance(editor, EditorWidget) and editor.file_path == path:
                self.editor_tabs.setCurrentIndex(i)
                self._presence.notify_file_opened(path)
                return

        editor = EditorWidget(path)
        if create and not path.exists():
            editor.set_untitled(True)

        editor.cursorPositionChanged.connect(self._on_editor_cursor_changed)
        editor.selectionChanged.connect(self._sync_context)
        editor.textChanged.connect(self._sync_context)
        editor.modified_changed.connect(lambda _m, ed=editor: self._update_tab_title(ed))
        self._inline_assists[editor] = InlineAssistant(editor, self._ai_client)
        self._doc_adapters[editor] = DocumentAdapter(editor, manager=self._team_manager)

        name = path.name if path.exists() else f"{path.name} (new)"
        idx = self.editor_tabs.addTab(editor, name)
        tab_icon_px = 20 if active_touch_mode() else 16
        self.editor_tabs.setTabIcon(idx, file_icon(path, tab_icon_px))
        self.editor_tabs.setIconSize(QSize(tab_icon_px, tab_icon_px))
        self._install_tab_close_button(idx)
        self.editor_tabs.setCurrentIndex(idx)
        self._presence.notify_file_opened(path)

        get_bus().publish(EventTopic.FILE_OPENED, {"path": str(path)}, source="main_window")
        self._sync_context()

    def _on_editor_cursor_changed(self) -> None:
        editor = self._current_editor()
        if editor:
            self.status_cursor.setText(f"Ln {editor.current_line()}, Col {editor.current_column()}")

    def _on_tab_context_menu(self, pos: QPoint) -> None:
        tab_bar = self.editor_tabs.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0:
            return

        editor = self.editor_tabs.widget(index)
        menu = QMenu(self)

        close_act = QAction("Close Tab", self)
        set_icon(close_act, "x", None, 14)
        close_act.triggered.connect(lambda: self._on_tab_close_requested(index))
        menu.addAction(close_act)

        close_others_act = QAction("Close Other Tabs", self)
        set_icon(close_others_act, "x-circle", None, 14)
        close_others_act.setEnabled(self.editor_tabs.count() > 1)
        close_others_act.triggered.connect(lambda: self._close_other_tabs(index))
        menu.addAction(close_others_act)

        close_all_act = QAction("Close All Tabs", self)
        set_icon(close_all_act, "x-square", "danger", 14)
        close_all_act.triggered.connect(self._close_all_tabs)
        menu.addAction(close_all_act)

        if isinstance(editor, EditorWidget):
            menu.addSeparator()
            save_act = QAction("Save", self)
            set_icon(save_act, "save", None, 14)
            save_act.triggered.connect(lambda: self._save_specific_editor(editor))
            menu.addAction(save_act)

            copy_path_act = QAction("Copy File Path", self)
            set_icon(copy_path_act, "copy", None, 14)
            copy_path_act.triggered.connect(
                lambda: QApplication.clipboard().setText(str(editor.file_path))  # type: ignore[union-attr]
            )
            menu.addAction(copy_path_act)

        menu.exec(tab_bar.mapToGlobal(pos))

    def _save_specific_editor(self, editor: EditorWidget) -> None:
        if editor.save():
            self._update_tab_title(editor)
            self._sync_context()

    def prepare_for_update_restart(self) -> list[str]:
        """Auto-save existing modified files before the updater restarts DevRoom.

        Returns titles of editors that still have unsaved changes and cannot be
        saved automatically (new/untitled files), so the Updates tab can ask
        the user to save them instead of silently losing work.
        """
        unsaved: list[str] = []
        for i in range(self.editor_tabs.count()):
            editor = self.editor_tabs.widget(i)
            if not isinstance(editor, EditorWidget) or not editor.is_modified:
                continue
            title = self.editor_tabs.tabText(i).lstrip("● ").strip() or editor.file_path.name
            if getattr(editor, "_untitled", False) or not editor.file_path.exists():
                unsaved.append(title)
                continue
            try:
                if editor.save():
                    self._update_tab_title(editor)
                else:
                    unsaved.append(title)
            except Exception:  # noqa: BLE001
                logger.exception("Could not auto-save %s before update", editor.file_path)
                unsaved.append(title)
        if unsaved:
            return unsaved
        try:
            self._sync_context()
        except Exception:  # noqa: BLE001
            pass
        return []

    def _close_other_tabs(self, keep_index: int) -> None:
        keep_widget = self.editor_tabs.widget(keep_index)
        for i in range(self.editor_tabs.count() - 1, -1, -1):
            if self.editor_tabs.widget(i) is not keep_widget:
                self._on_tab_close_requested(i)

    def _install_tab_close_button(self, index: int) -> None:
        """Give tab ``index`` a theme-aware close (X) button instead of the native one."""
        attach_tab_close_button(
            self.editor_tabs, index, self._on_tab_close_button_clicked
        )

    def _on_tab_close_button_clicked(self) -> None:
        # Resolve the index at click time: tabs can be reordered or closed
        # after the button was installed, so a captured index may be stale.
        button = self.sender()
        index = tab_index_for_button(self.editor_tabs.tabBar(), button)
        if index is not None:
            self._on_tab_close_requested(index)

    def _close_all_tabs(self) -> None:
        for i in range(self.editor_tabs.count() - 1, -1, -1):
            self._on_tab_close_requested(i)

    def _on_tab_close_requested(self, index: int) -> None:
        if index < 0 or index >= self.editor_tabs.count():
            return
        editor = self.editor_tabs.widget(index)
        if isinstance(editor, EditorWidget) and editor.is_modified:
            reply = QMessageBox.question(
                self,
                "Unsaved changes",
                f"'{self.editor_tabs.tabText(index)}' has unsaved changes. Close anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if isinstance(editor, EditorWidget):
            self._cleanup_editor_helpers(editor)
        self.editor_tabs.removeTab(index)
        self._sync_context()

    def _on_tab_changed(self, index: int) -> None:
        editor = self.editor_tabs.widget(index)
        if isinstance(editor, EditorWidget):
            self.status_cursor.setText(f"Ln {editor.current_line()}, Col {editor.current_column()}")
            self._presence.notify_file_opened(editor.file_path)
        self._sync_context()

    def _current_editor(self) -> Optional[EditorWidget]:
        w = self.editor_tabs.currentWidget()
        return w if isinstance(w, EditorWidget) else None

    def _on_save(self) -> None:
        editor = self._current_editor()
        if editor and editor.save():
            self._update_tab_title(editor)
            self._sync_context()

    def _on_save_as(self) -> None:
        editor = self._current_editor()
        if not editor:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save As", str(editor.file_path))
        if path and editor.save_as(Path(path)):
            self._update_tab_title(editor)
            self._sync_context()
        elif path:
            QMessageBox.warning(self, "Save As", "Could not save the file to the selected location.")

    def _on_undo(self) -> None:
        editor = self._current_editor()
        if editor:
            editor.undo()

    def _on_redo(self) -> None:
        editor = self._current_editor()
        if editor:
            editor.redo()

    # ── run & AI animated debug ──────────────────────────────────────────
    def _on_run_file(self) -> None:
        editor = self._current_editor()
        if not editor or not editor.file_path.exists():
            QMessageBox.information(self, "Run", "Please save the file first.")
            return
        if editor.is_modified:
            if not editor.save():
                QMessageBox.warning(
                    self,
                    "Run",
                    "Could not save the current file; not running possibly stale code.",
                )
                return
            self._update_tab_title(editor)
        get_context().clear_errors()
        self.terminal.run_python(editor.file_path)

    def _on_debug_file(self) -> None:
        editor = self._current_editor()
        if not editor:
            QMessageBox.information(self, "AI Debug", "Open a Python file first.")
            return
        if not self._config.get_bool("inline_debug", True):
            QMessageBox.information(
                self,
                "AI Debug",
                "AI Debug is turned off. Enable it in Settings → AI (Inline features).",
            )
            return
        if not self._ai_client:
            QMessageBox.information(
                self,
                "AI Model Required",
                "Please load a local model first in AI → Settings → Models to use AI Debug.",
            )
            return
        if self._debug_worker and self._debug_worker.isRunning():
            return

        code = editor.toPlainText()
        if not code.strip():
            return

        if editor.file_path.exists():
            backup_file(editor.file_path)

        self._start_debug_job(editor, source_code=code, continue_from="")

    def _start_debug_job(
        self,
        editor: EditorWidget,
        source_code: Optional[str] = None,
        continue_from: str = "",
    ) -> None:
        if not self._ai_client:
            return
        code = source_code if source_code is not None else editor.toPlainText()
        editor.start_debug_scan_animation()
        if not getattr(self, "_kb_focus_mode", False):
            self.right_tabs.setVisible(True)
        self.right_tabs.setCurrentWidget(self.ai_panel)
        label = (
            f"AI Continuing Debug {editor.file_path.name}..."
            if continue_from
            else f"AI Scanning {editor.file_path.name}..."
        )
        self.ai_panel.status_label.setText(label)

        self._debug_worker = _AIDebugWorker(
            self._ai_client,
            editor.file_path.name,
            code,
            continue_from=continue_from,
            parent=self,
        )
        self._debug_worker.debug_ready.connect(
            lambda fixed, summary, trunc, ed=editor, orig=code: (
                self._on_debug_ready(ed, orig, fixed, summary, trunc)
            )
        )
        self._debug_worker.debug_failed.connect(
            lambda err, ed=editor: self._on_debug_failed(ed, err)
        )
        self._debug_worker.start()

    def _on_debug_ready(
        self,
        editor: EditorWidget,
        original_code: str,
        fixed_code: str,
        summary: str,
        truncated: bool,
    ) -> None:
        orig_lines = len(original_code.splitlines())
        fixed_lines = len(fixed_code.splitlines()) if fixed_code else 0
        looks_incomplete = truncated or (
            bool(fixed_code) and orig_lines > 25 and fixed_lines < int(orig_lines * 0.85)
        )

        def _after_anim() -> None:
            self._update_tab_title(editor)
            self._sync_context()
            self.ai_panel.status_label.setText("")
            self.ai_panel.add_assistant_message(
                f"AI Debug Report for {editor.file_path.name}:\n\n{summary}"
            )
            if looks_incomplete:
                ans = QMessageBox.question(
                    self,
                    "AI Debug Stopped Early",
                    "AI may have run out of output space before finishing all lines.\n"
                    "Click 'Yes' to continue debugging the remaining code.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if ans == QMessageBox.StandardButton.Yes:
                    self._start_debug_job(
                        editor,
                        source_code=original_code,
                        continue_from=fixed_code or editor.toPlainText(),
                    )

        editor.finish_debug_scan_animation(fixed_code or None, on_complete=_after_anim)

    def _on_debug_failed(self, editor: EditorWidget, err: str) -> None:
        editor.finish_debug_scan_animation(None)
        self.ai_panel.status_label.setText("")
        QMessageBox.critical(self, "AI Debug Failed", err)

    # ── view toggles ─────────────────────────────────────────────────────
    def _toggle_ai_panel(self) -> None:
        if getattr(self, "_kb_focus_mode", False):
            # Panels stay hidden while the on-screen keyboard is open.
            return
        if not self.right_tabs.isVisible():
            self.right_tabs.setVisible(True)
            self.right_tabs.setCurrentWidget(self.ai_panel)
        elif self.right_tabs.currentWidget() is self.ai_panel:
            self.right_tabs.setVisible(False)
        else:
            self.right_tabs.setCurrentWidget(self.ai_panel)

    def _toggle_terminal(self) -> None:
        if getattr(self, "_kb_focus_mode", False):
            # Terminal stays hidden while the on-screen keyboard is open.
            return
        self.terminal.setVisible(not self.terminal.isVisible())

    # ── project management ───────────────────────────────────────────────
    def _get_project_manager_window(self):
        """Lazily create (and wire) the Project Manager window."""
        if self._pm_window is None:
            from ui.project_management import ProjectManagerWindow

            window = ProjectManagerWindow(self, store=get_project_store())
            window.data_changed.connect(self._on_pm_data_changed)
            window.open_file_requested.connect(self._open_editor_for_path)
            window.open_workspace_requested.connect(self._open_workspace_path)
            self._pm_window = window
        return self._pm_window

    def _workspace_root_or_none(self):
        return self._workspace.root if self._workspace.is_open else None

    def _on_open_project_manager(self) -> None:
        window = self._get_project_manager_window()
        window.present(self._workspace_root_or_none())

    def _on_new_project(self) -> None:
        window = self._get_project_manager_window()
        window.present(self._workspace.root if self._workspace.root else None)
        window.new_project()

    def _on_new_project_task(self) -> None:
        window = self._get_project_manager_window()
        root = self._workspace.root if self._workspace.root else None
        store = get_project_store()
        if not store.projects(include_archived=False):
            window.present(root)
            window.new_project()
            return
        window.present(root)
        window.new_task("todo")

    def _on_import_workspace_project(self) -> None:
        if not self._workspace.is_open or self._workspace.root is None:
            QMessageBox.information(
                self,
                "Import Workspace",
                "Open a folder first (File → Open Folder…), then import it as a project.",
            )
            return
        root = self._workspace.root
        store = get_project_store()
        existing = store.find_project_by_workspace(root)
        try:
            project = store.ensure_project_for_workspace(
                name=root.name,
                workspace_path=str(root),
                description=f"Project for workspace {root}",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Import Workspace", str(exc))
            return
        window = self._get_project_manager_window()
        window.present(root)
        window.select_project(project.id)
        if existing is not None:
            self.statusBar().showMessage(
                f"Workspace is already linked to project “{project.name}”", 4000
            )
        else:
            self.statusBar().showMessage(
                f"Workspace “{root.name}” imported as a project", 4000
            )

    def _on_pm_data_changed(self) -> None:
        self._update_pm_status()

    def _update_pm_status(self) -> None:
        btn = getattr(self, "status_pm", None)
        if btn is None:
            return
        try:
            store = get_project_store()
        except Exception:  # noqa: BLE001
            logger.debug("Could not read project management store", exc_info=True)
            return
        root = self._workspace.root if self._workspace is not None else None
        project = store.find_project_by_workspace(root) if root is not None else None
        if project is not None:
            stats = store.project_stats(project.id)
            text = f"Tasks: {stats.done}/{stats.total}"
            if stats.overdue:
                text += f" · {stats.overdue} overdue"
            btn.setToolTip(
                f"Project “{project.name}” — {stats.open} open task(s). "
                "Click to open Project Manager"
            )
        else:
            projects = store.projects()
            if projects:
                total = 0
                done = 0
                for proj in projects:
                    stats = store.project_stats(proj.id)
                    total += stats.total
                    done += stats.done
                text = f"Tasks: {done}/{total}"
                btn.setToolTip(
                    "Open Project Manager (no project is linked to the current workspace yet)"
                )
            else:
                text = "Tasks: —"
                btn.setToolTip("Open Project Manager to plan your work")
        btn.setText(text)

    # ── settings ─────────────────────────────────────────────────────────
    def _on_open_model_manager(self) -> None:
        from ui.widgets.model_manager import ModelManagerDialog

        dlg = ModelManagerDialog(self)
        dlg.exec()
        # Accepting the dialog persists backend settings (external server URL
        # or clearing it); apply them to the running AI client immediately.
        try:
            self._apply_ai_backend_config()
        except Exception:  # noqa: BLE001
            logger.exception("Could not apply model server settings from Model Manager")

    def _on_open_model_hub(self) -> None:
        from ui.widgets.pro_tools import ModelHubDialog

        hw = None
        try:
            from ai.hardware import detect_hardware

            hw = detect_hardware()
        except Exception:  # noqa: BLE001
            hw = None
        dlg = ModelHubDialog(self, hw=hw)
        dlg.exec()

    def _on_undo_last_agent_turn(self) -> None:
        from agent.checkpoints import undo_last_turn

        root = self._workspace_root_or_none()
        if root is None:
            QMessageBox.information(
                self,
                "Undo Agent Turn",
                "Open a project folder first; agent checkpoints are stored per project.",
            )
            return
        result = undo_last_turn(root)
        if result.get("ok"):
            self.statusBar().showMessage(
                f"Undid the last agent turn ({result.get('restored', 0)} change(s) reverted).",
                6000,
            )
            get_bus().publish("workspace.changed", {"path": str(root)}, source="agent.undo")
        else:
            detail = result.get("error") or "; ".join(result.get("errors") or []) or "Undo failed."
            QMessageBox.information(self, "Undo Agent Turn", detail)

    def _on_share_ai_chat(self) -> None:
        if not self._team_manager.state.is_active:
            self.statusBar().showMessage(
                "Host or join a team session first to share an AI chat.", 4000
            )
            return
        snapshot = self.ai_panel.current_conversation_snapshot()
        if not snapshot.get("messages"):
            QMessageBox.information(
                self,
                "Share AI Chat",
                "The current AI chat is empty — start a conversation first.",
            )
            return
        try:
            self._session_share.share_current(
                snapshot.get("title") or "AI chat",
                snapshot.get("messages") or [],
                conversation_id=snapshot.get("id") or "",
            )
            self.statusBar().showMessage(
                "Shared the current AI chat with the team (Team → Team Shared Chats).", 5000
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not share AI chat")
            QMessageBox.warning(self, "Share AI Chat", f"Could not share this chat:\n{exc}")

    def _on_open_team_shared_chats(self) -> None:
        if not self._team_manager.state.is_active:
            self.statusBar().showMessage(
                "Host or join a team session first to view shared AI chats.", 4000
            )
            return
        from ui.widgets.pro_tools import TeamSharedChatsDialog

        dlg = TeamSharedChatsDialog(self)
        dlg.exec()
        if dlg.imported_any:
            try:
                self.ai_panel._reload_history_combo()
            except Exception:  # noqa: BLE001
                pass

    def _on_open_onboarding(self) -> None:
        from ui.widgets.pro_tools import OnboardingDialog

        dlg = OnboardingDialog(self, config=self._config)
        dlg.exec()

    def _on_open_system_dashboard(self) -> None:
        from ui.widgets.pro_tools import SystemDashboardDialog

        dlg = SystemDashboardDialog(self, client=self._remote_ai_client or self._ai_client)
        dlg.exec()

    def _on_open_settings(self) -> None:
        dlg = SettingsDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._apply_runtime_settings()

    def _apply_runtime_settings(self) -> None:
        """Push settings that affect already-open editor/terminal widgets."""
        try:
            self.terminal.apply_settings()
        except Exception:  # noqa: BLE001
            logger.exception("Could not apply terminal settings")
        for i in range(self.editor_tabs.count()):
            widget = self.editor_tabs.widget(i)
            if isinstance(widget, EditorWidget):
                try:
                    widget.apply_settings()
                except Exception:  # noqa: BLE001
                    logger.exception("Could not apply editor settings")
        for assist in list(self._inline_assists.values()):
            try:
                assist.apply_settings()
            except Exception:  # noqa: BLE001
                logger.exception("Could not apply inline assistant settings")
        # Settings → Models may have switched between bundled local and
        # external OpenAI-compatible server.
        try:
            self._apply_ai_backend_config()
        except Exception:  # noqa: BLE001
            logger.exception("Could not apply model server settings")

    # ── about ────────────────────────────────────────────────────────────
    def _on_about(self) -> None:
        from app.version import COPYRIGHT, GITHUB_REPO_URL, TAGLINE

        QMessageBox.about(
            self,
            "About DevRoom",
            "<h2>DevRoom</h2>"
            "<p>AI-Native Python IDE &amp; LAN Team Environment</p>"
            f"<p>Version {APP_VERSION}</p>"
            "<p>A fully local, offline AI and LAN collaborative coding environment.</p>"
            f"<p><b>{TAGLINE}</b></p>"
            f"<p>{COPYRIGHT}</p>"
            "<p>Free &amp; open source — forever. You may use, study, share and improve "
            "DevRoom under the GPL-3.0 license, but you may not rebrand it, claim it as "
            "your own, or sell it.</p>"
            f"<p><a href='{GITHUB_REPO_URL}'>{GITHUB_REPO_URL}</a></p>",
        )
