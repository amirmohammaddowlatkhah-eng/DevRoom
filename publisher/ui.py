# DevRoom — publisher/ui.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""PySide6 user interface of the DevRoom Release Publisher."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.version import APP_NAME, APP_VERSION, GITHUB_OWNER, GITHUB_REPO, TAGLINE
from publisher.github import GitHubClient, resolve_token
from publisher.release_ops import (
    ReleaseError,
    ReleaseRequest,
    compose_release_body,
    extract_changelog_section,
    list_snapshots,
    next_patch,
    normalize_version_input,
    release_has_installer_asset,
    release_status_label,
    restore_public_access,
    run_release,
    snapshot_project,
    take_everything_offline,
)
from publisher.settings import (
    DEFAULTS,
    DEFAULT_TITLE_TEMPLATE,
    load_settings,
    parse_topics,
    save_settings,
)
from publisher.toolchain import gh_auth_token

ROOT = Path(__file__).resolve().parent.parent
TAG_RE = __import__("re").compile(r"^\d+\.\d+\.\d+$")

_EXTRA_QSS_TEMPLATE = """
#pubHeader {
    background-color: rgba(137, 180, 250, 0.07);
    border: 1px solid rgba(137, 180, 250, 0.22);
    border-radius: 12px;
}
#pubTitle { font-size: 20px; font-weight: 700; color: @text@; }
#pubSubtitle { color: @muted@; }
#pubPill {
    background-color: rgba(166, 227, 161, 0.12);
    border: 1px solid rgba(166, 227, 161, 0.45);
    border-radius: 12px;
    color: @pill_text@;
    font-weight: 600;
    padding: 5px 12px;
}
#pubHint { color: @muted@; font-size: 12px; }
#pubLog {
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 12px;
    border-radius: 8px;
}
#pubStatus { font-weight: 600; }
QGroupBox::title { color: @text@; subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QPushButton#primary { font-size: 14px; padding: 8px 22px; }
"""

_PALETTES = {
    "dark": {"text": "#cad3f5", "muted": "#a6adc8", "pill_text": "#a6e3a1"},
    "light": {"text": "#4c4f69", "muted": "#6c6f85", "pill_text": "#1e7d43"},
}


def extra_qss(theme: str = "dark") -> str:
    """Publisher-specific styles layered on top of the DevRoom theme."""
    qss = _EXTRA_QSS_TEMPLATE
    for key, value in _PALETTES.get(theme, _PALETTES["dark"]).items():
        qss = qss.replace(f"@{key}@", value)
    return qss


# ── background workers ───────────────────────────────────────────────────
class PublishThread(QThread):
    """Runs :func:`publisher.release_ops.run_release` off the UI thread."""

    log = Signal(str)
    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, request: ReleaseRequest, parent=None):
        super().__init__(parent)
        self.request = request

    def run(self) -> None:  # noqa: D401
        try:
            result = run_release(self.request, log=self.log.emit)
        except ReleaseError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.succeeded.emit(result)


class AuthThread(QThread):
    """Checks a GitHub token + repository access in the background."""

    done = Signal(bool, str)

    def __init__(self, token: str, owner: str, repo: str, parent=None):
        super().__init__(parent)
        self.token, self.owner, self.repo = token, owner, repo

    def run(self) -> None:  # noqa: D401
        try:
            client = GitHubClient(self.token, self.owner, self.repo, timeout=20)
            user = client.get_user()
            info = client.get_repo()
            scopes, note = client.check_scopes()
            lines = [f"✓ Authenticated as @{user.get('login', '?')} ({user.get('name') or 'no display name'})"]
            if info is None:
                lines.append(f"✗ Repository {self.owner}/{self.repo} was not found or is not accessible.")
            else:
                can_push = bool((info.get("permissions") or {}).get("push"))
                lines.append(
                    f"{'✓' if can_push else '✗'} Repository {info.get('full_name')} — "
                    f"{'push access' if can_push else 'NO push access'}"
                )
                private = info.get("private")
                lines.append(f"  visibility: {'private' if private else 'public'} · default branch: {info.get('default_branch')}")
            if scopes is None:
                lines.append(f"  token: {note}")
            else:
                lines.append(f"  token scopes: {', '.join(scopes) or '(none)'}")
                missing = [s for s in ("repo", "workflow") if s not in scopes]
                if missing:
                    lines.append("  ⚠ missing scopes: " + ", ".join(missing) + " — tags need 'repo', workflow files need 'workflow'")
            ok = info is not None and bool((info.get("permissions") or {}).get("push"))
            self.done.emit(ok, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, f"✗ {exc}")


class AccessRefreshThread(QThread):
    """Loads the repository visibility + the full release list from GitHub."""

    done = Signal(bool, object, object, str)  # ok, repo_info, releases, error

    def __init__(self, token: str, owner: str, repo: str, parent=None):
        super().__init__(parent)
        self.token, self.owner, self.repo = token, owner, repo

    def run(self) -> None:  # noqa: D401
        try:
            client = GitHubClient(self.token, self.owner, self.repo, timeout=25)
            info = client.get_repo()
            if info is None:
                self.done.emit(False, None, None, f"repository {self.owner}/{self.repo} was not found or the token cannot access it")
                return
            releases = client.list_releases()
            self.done.emit(True, info, releases, "")
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, None, None, str(exc))


class AccessToggleThread(QThread):
    """Takes the whole project offline (private) or brings it back online."""

    log = Signal(str)
    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, token: str, owner: str, repo: str, go_offline: bool, state: dict, parent=None):
        super().__init__(parent)
        self.token, self.owner, self.repo = token, owner, repo
        self.go_offline = go_offline
        self.state = dict(state or {})

    def run(self) -> None:  # noqa: D401
        try:
            client = GitHubClient(self.token, self.owner, self.repo, timeout=30)
            if self.go_offline:
                result = take_everything_offline(client, log=self.log.emit)
            else:
                result = restore_public_access(client, self.state, log=self.log.emit)
        except ReleaseError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.succeeded.emit(result)


# ── main window ──────────────────────────────────────────────────────────
class PublisherWindow(QMainWindow):
    def __init__(self, project_root: Path | None = None, parent=None):
        super().__init__(parent)
        self.root = Path(project_root or ROOT).resolve()
        self.settings = load_settings()
        self._worker: PublishThread | None = None
        self._auth_worker: AuthThread | None = None
        self._access_refresh_worker: AccessRefreshThread | None = None
        self._access_worker: AccessToggleThread | None = None
        self._repo_info: dict | None = None
        self._releases: list[dict] = []
        self._repo_private: bool | None = None
        self._title_auto = True
        self._release_url = ""

        self.setWindowTitle(f"{APP_NAME} Release Publisher")
        icon = self.root / "assets" / "icons" / "logo.png"
        if icon.is_file():
            self.setWindowIcon(QIcon(str(icon)))
        self.resize(1180, 880)
        self.setMinimumSize(980, 720)

        self._build_ui()
        self._apply_settings_to_ui(self.settings)
        self._connect_signals()
        self._refresh_preview()
        self._refresh_snapshot_tab()

    # ── UI construction ──────────────────────────────────────────────────
    def _build_ui(self) -> None:
        central = QWidget(self)
        root_lay = QVBoxLayout(central)
        root_lay.setContentsMargins(16, 14, 16, 12)
        root_lay.setSpacing(10)

        # header
        header = QFrame()
        header.setObjectName("pubHeader")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(16, 12, 16, 12)
        hl.setSpacing(14)
        logo = QLabel()
        logo_pix = self.root / "assets" / "icons" / "logo.png"
        if logo_pix.is_file():
            from PySide6.QtGui import QPixmap

            logo.setPixmap(QPixmap(str(logo_pix)).scaled(46, 46, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        hl.addWidget(logo)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        t = QLabel(f"{APP_NAME} Release Publisher")
        t.setObjectName("pubTitle")
        sub = QLabel(f"Write the release page, tune the settings, press one button.  ·  {TAGLINE}")
        sub.setObjectName("pubSubtitle")
        titles.addWidget(t)
        titles.addWidget(sub)
        hl.addLayout(titles, 1)
        self.project_pill = QLabel(f"project v{APP_VERSION}")
        self.project_pill.setObjectName("pubPill")
        hl.addWidget(self.project_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        root_lay.addWidget(header)

        # tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_page_tab(), "Release Page")
        self.tabs.addTab(self._build_settings_tab(), "Page Settings")
        self.tabs.addTab(self._build_account_tab(), "GitHub Account")
        self.access_tab = self._build_access_tab()
        self.tabs.addTab(self.access_tab, "Releases & Access")
        self.snapshot_tab = self._build_snapshot_tab()
        self.tabs.addTab(self.snapshot_tab, "Snapshots")
        root_lay.addWidget(self.tabs, 1)

        # log
        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("pubLog")
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(140)
        self.log_box.setPlaceholderText("Publishing log appears here …")
        root_lay.addWidget(self.log_box)

        # action bar
        bar = QHBoxLayout()
        self.status_label = QLabel("Ready.")
        self.status_label.setObjectName("pubStatus")
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedWidth(150)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.open_btn = QPushButton("Open release page")
        self.open_btn.setEnabled(False)
        self.open_btn.setToolTip("Open the published GitHub Release in your browser")
        self.publish_btn = QPushButton("Publish Release")
        self.publish_btn.setObjectName("primary")
        self.publish_btn.setMinimumHeight(42)
        self.publish_btn.setToolTip("Bump the version, snapshot, tag, build on GitHub Actions and publish the release page")
        bar.addWidget(self.status_label, 1)
        bar.addWidget(self.progress)
        bar.addWidget(self.open_btn)
        bar.addWidget(self.publish_btn)
        root_lay.addLayout(bar)

        self.setCentralWidget(central)
        self._set_icons()

    def _set_icons(self) -> None:
        try:
            from ui.common.icons import set_icon

            set_icon(self.publish_btn, "rocket", None, 17)
            set_icon(self.open_btn, "external-link", None, 14)
        except Exception:  # noqa: BLE001 — icons are cosmetic
            pass

    def _build_page_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # release title
        g_title = QGroupBox("Release title")
        gl = QVBoxLayout(g_title)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("DevRoom v0.0.3")
        gl.addWidget(self.title_edit)
        hint = QLabel("Big heading of the GitHub Release page. It follows the version automatically until you edit it.")
        hint.setObjectName("pubHint")
        hint.setWordWrap(True)
        gl.addWidget(hint)
        lay.addWidget(g_title)

        # notes + preview
        g_notes = QGroupBox("Release notes — the text of the release page (Markdown)")
        nl = QVBoxLayout(g_notes)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Section:"))
        self.section_combo = QComboBox()
        self.section_combo.addItems(["Added", "Changed", "Fixed", "Removed", "Security", "Deprecated"])
        self.section_combo.setFixedWidth(130)
        bar.addWidget(self.section_combo)
        self.insert_btn = QPushButton("Insert section")
        bar.addWidget(self.insert_btn)
        bar.addStretch(1)
        self.load_changelog_btn = QPushButton("Load from CHANGELOG")
        self.template_btn = QPushButton("Reset template")
        bar.addWidget(self.load_changelog_btn)
        bar.addWidget(self.template_btn)
        nl.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.notes_edit = QPlainTextEdit()
        mono = QFont("Consolas", 10)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.notes_edit.setFont(mono)
        self.notes_edit.setPlaceholderText("### Added\n\n- Something new …")
        self.preview = QTextBrowser()
        self.preview.setOpenExternalLinks(True)
        self.preview.setPlaceholderText("Live preview of the release page …")
        split.addWidget(self.notes_edit)
        split.addWidget(self.preview)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        nl.addWidget(split, 1)
        hint2 = QLabel(
            "This text is written to CHANGELOG.md, built in the installer, stored in the GitHub Release body and "
            "shown once in DevRoom's “What's new” window after users auto-update."
        )
        hint2.setObjectName("pubHint")
        hint2.setWordWrap(True)
        nl.addWidget(hint2)
        lay.addWidget(g_notes, 1)

        # footer
        g_footer = QGroupBox("Footer text — appended under the notes")
        fl = QVBoxLayout(g_footer)
        self.footer_edit = QPlainTextEdit()
        self.footer_edit.setFont(mono)
        self.footer_edit.setFixedHeight(122)
        self.footer_edit.setPlaceholderText("---\n**Download:** `DevRoom-Setup-{version}.exe` …")
        fl.addWidget(self.footer_edit)
        hint3 = QLabel("Placeholders: {version} · {tag} · {installer} · {checksums} · {owner} · {repo} · {repo_url} · {tagline}")
        hint3.setObjectName("pubHint")
        hint3.setWordWrap(True)
        fl.addWidget(hint3)
        lay.addWidget(g_footer)
        return tab

    def _build_settings_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # version & tag
        g_ver = QGroupBox("Version and tag")
        form = QFormLayout(g_ver)
        row = QHBoxLayout()
        self.version_edit = QLineEdit()
        self.version_edit.setFixedWidth(140)
        self.version_edit.setPlaceholderText("0.0.3")
        self.next_btn = QPushButton("Next patch")
        self.next_btn.setToolTip("Increment the project's current version by one patch number")
        self.tag_label = QLabel("v0.0.3")
        self.tag_label.setObjectName("pubPill")
        row.addWidget(self.version_edit)
        row.addWidget(self.next_btn)
        row.addSpacing(10)
        row.addWidget(QLabel("Git tag:"))
        row.addWidget(self.tag_label)
        row.addStretch(1)
        form.addRow("New version:", row)
        self.ver_hint = QLabel(
            f"Current project version: v{APP_VERSION}. Publishing bumps app/version.py, adds the CHANGELOG.md "
            "section and creates the snapshot folder + tag for the new version."
        )
        self.ver_hint.setObjectName("pubHint")
        self.ver_hint.setWordWrap(True)
        form.addRow("", self.ver_hint)
        lay.addWidget(g_ver)

        # repository
        g_repo = QGroupBox("Release page settings (repository)")
        form2 = QFormLayout(g_repo)
        row = QHBoxLayout()
        self.owner_edit = QLineEdit()
        self.owner_edit.setPlaceholderText("owner")
        self.repo_edit = QLineEdit()
        self.repo_edit.setPlaceholderText("DevRoom")
        row.addWidget(self.owner_edit, 1)
        row.addWidget(QLabel("/"))
        row.addWidget(self.repo_edit, 1)
        form2.addRow("Repository:", row)
        self.branch_edit = QLineEdit()
        self.branch_edit.setPlaceholderText("main")
        form2.addRow("Target branch:", self.branch_edit)
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Short description shown at the top of the repository page")
        form2.addRow("Description:", self.desc_edit)
        self.homepage_edit = QLineEdit()
        self.homepage_edit.setPlaceholderText("https://github.com/owner/repo/releases/latest")
        form2.addRow("Homepage:", self.homepage_edit)
        self.topics_edit = QLineEdit()
        self.topics_edit.setPlaceholderText("ai-ide, python-ide, local-llm, …")
        form2.addRow("Topics:", self.topics_edit)
        hint = QLabel(
            "Description, homepage and topics are applied to the repository page when “Update repository "
            "description, homepage and topics” is enabled below (comma separated, max 20 topics)."
        )
        hint.setObjectName("pubHint")
        hint.setWordWrap(True)
        form2.addRow("", hint)
        lay.addWidget(g_repo)

        # page flags + pipeline in two columns
        cols = QHBoxLayout()
        g_flags = QGroupBox("Release page flags")
        grid = QGridLayout(g_flags)
        self.draft_chk = QCheckBox("Draft — keep the release hidden")
        self.prerelease_chk = QCheckBox("Pre-release")
        self.latest_chk = QCheckBox("Mark as the latest release (auto-update channel)")
        self.latest_chk.setToolTip("Installed DevRoom copies update themselves from the latest non-draft, non-prerelease release.")
        grid.addWidget(self.draft_chk, 0, 0)
        grid.addWidget(self.prerelease_chk, 0, 1)
        grid.addWidget(self.latest_chk, 1, 0, 1, 2)
        cols.addWidget(g_flags, 1)

        g_pipe = QGroupBox("One-button pipeline")
        pl = QVBoxLayout(g_pipe)
        self.snapshot_chk = QCheckBox("Save a full copy of the project into V<version>/ (includes this publisher)")
        self.metadata_chk = QCheckBox("Update repository description, homepage and topics")
        self.wait_chk = QCheckBox("Wait for the GitHub Actions build to finish")
        self.overwrite_chk = QCheckBox("Overwrite an existing tag and release (re-run the build)")
        self.overwrite_chk.setToolTip("Enable this to re-run the release for a version whose tag already exists.")
        for chk in (self.snapshot_chk, self.metadata_chk, self.wait_chk, self.overwrite_chk):
            pl.addWidget(chk)
        pl.addStretch(1)
        cols.addWidget(g_pipe, 1)
        lay.addLayout(cols)

        solid = QLabel(
            "One click runs: bump app/version.py → update CHANGELOG.md → snapshot V<version>/ → "
            "git commit + push + tag → GitHub Actions build → release page texts → repository page settings."
        )
        solid.setObjectName("pubHint")
        solid.setWordWrap(True)
        lay.addWidget(solid)
        lay.addStretch(1)
        return tab

    def _build_account_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        g = QGroupBox("GitHub token")
        v = QVBoxLayout(g)
        row = QHBoxLayout()
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("ghp_… / github_pat_…  (leave empty to use the GitHub CLI login)")
        self.show_token_chk = QCheckBox("Show")
        self.gh_token_btn = QPushButton("Use gh CLI token")
        self.gh_token_btn.setToolTip("Copy the token of your local 'gh auth login' session (gh auth token)")
        row.addWidget(self.token_edit, 1)
        row.addWidget(self.show_token_chk)
        row.addWidget(self.gh_token_btn)
        v.addLayout(row)
        row2 = QHBoxLayout()
        self.remember_chk = QCheckBox("Remember token on this computer (%APPDATA%/DevRoom/publisher.json)")
        self.test_btn = QPushButton("Test connection")
        row2.addWidget(self.remember_chk, 1)
        row2.addWidget(self.test_btn)
        v.addLayout(row2)
        self.auth_label = QLabel("Not checked yet — press “Test connection”.")
        self.auth_label.setObjectName("pubHint")
        self.auth_label.setWordWrap(True)
        self.auth_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.auth_label)
        lay.addWidget(g)

        g2 = QGroupBox("How authentication works")
        v2 = QVBoxLayout(g2)
        info = QLabel(
            "<p>The publisher uses the first available token, in this order:</p>"
            "<ol>"
            "<li>the token typed above (saved only if “Remember token” is checked),</li>"
            "<li>the <code>GITHUB_TOKEN</code> or <code>GH_TOKEN</code> environment variable,</li>"
            "<li>an existing GitHub CLI login (<code>gh auth login</code> → <code>gh auth token</code>).</li>"
            "</ol>"
            "<p><b>Needed permissions:</b> a classic token with the <code>repo</code> and <code>workflow</code> scopes "
            "(pushing tags and the release workflow), or a fine-grained token for this repository with "
            "Contents, Actions, Workflows and Administration read/write access.</p>"
            '<p>Create one: <a href="https://github.com/settings/tokens/new?scopes=repo,workflow&description=DevRoom%20Release%20Publisher">'
            "github.com/settings/tokens/new</a> · or run <code>gh auth refresh -h github.com -s workflow</code>.</p>"
        )
        info.setWordWrap(True)
        info.setOpenExternalLinks(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        v2.addWidget(info)
        lay.addWidget(g2)

        self.git_label = QLabel("")
        self.git_label.setObjectName("pubHint")
        self.git_label.setWordWrap(True)
        lay.addWidget(self.git_label)
        lay.addStretch(1)
        return tab

    def _build_access_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # ── public access switch ─────────────────────────────────────────
        g = QGroupBox("Public access — one-click switch for the whole project")
        v = QVBoxLayout(g)
        row = QHBoxLayout()
        self.access_state_label = QLabel("Checking the repository state …")
        self.access_state_label.setObjectName("pubStatus")
        self.access_state_label.setWordWrap(True)
        self.access_btn = QPushButton("Take everything offline")
        self.access_btn.setMinimumHeight(42)
        self.access_btn.setMinimumWidth(330)
        self.access_btn.setEnabled(False)
        row.addWidget(self.access_state_label, 1)
        row.addWidget(self.access_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addLayout(row)
        explain = QLabel(
            "<b>Take everything offline</b> hides the whole project from the public with one request: the "
            "repository becomes <b>private</b> (source code, all releases, installer downloads, changelog, issues, "
            "wiki) and GitHub Pages is unpublished if it was on. Installed DevRoom copies simply stop seeing updates "
            "while it is offline — no errors, no popups.<br>"
            "<b>Make everything public again</b> restores exactly what was there: the repository becomes public "
            "again (or stays private if it already was private before) and GitHub Pages is re-enabled.<br>"
            "The last state is remembered in <code>%APPDATA%/DevRoom/publisher.json</code>."
        )
        explain.setObjectName("pubHint")
        explain.setWordWrap(True)
        explain.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(explain)
        lay.addWidget(g)

        # ── releases list ────────────────────────────────────────────────
        g2 = QGroupBox("Releases — everything published on GitHub")
        v2 = QVBoxLayout(g2)
        bar = QHBoxLayout()
        self.releases_info = QLabel("Open this tab to load the releases.")
        self.releases_info.setObjectName("pubHint")
        self.releases_refresh_btn = QPushButton("Refresh")
        self.releases_open_btn = QPushButton("Open selected on GitHub")
        self.releases_open_btn.setEnabled(False)
        bar.addWidget(self.releases_info, 1)
        bar.addWidget(self.releases_refresh_btn)
        bar.addWidget(self.releases_open_btn)
        v2.addLayout(bar)
        self.releases_table = QTableWidget(0, 5)
        self.releases_table.setHorizontalHeaderLabels(["Tag", "Title", "Status", "Published", "Assets"])
        self.releases_table.verticalHeader().setVisible(False)
        self.releases_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.releases_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.releases_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.releases_table.setAlternatingRowColors(True)
        header = self.releases_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.releases_table.verticalHeader().setDefaultSectionSize(30)
        v2.addWidget(self.releases_table, 1)
        hint = QLabel(
            "Every release of the repository: drafts and pre-releases are listed too (they need the token). "
            "Status shows whether a release is the one installed DevRoom copies update from (<b>Latest</b>). "
            "Double-click a row to open its page on GitHub."
        )
        hint.setObjectName("pubHint")
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.RichText)
        v2.addWidget(hint)
        lay.addWidget(g2, 1)
        return tab

    def _build_snapshot_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        g = QGroupBox("Project snapshot — V<version>/")
        v = QVBoxLayout(g)
        self.snap_info = QLabel()
        self.snap_info.setWordWrap(True)
        self.snap_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.snap_info)
        row = QHBoxLayout()
        self.snapshot_now_btn = QPushButton("Save snapshot of the current version now")
        self.open_folder_btn = QPushButton("Open project folder")
        row.addWidget(self.snapshot_now_btn)
        row.addWidget(self.open_folder_btn)
        row.addStretch(1)
        v.addLayout(row)
        self.snap_list = QLabel()
        self.snap_list.setObjectName("pubHint")
        self.snap_list.setWordWrap(True)
        v.addWidget(self.snap_list)
        lay.addWidget(g)

        g2 = QGroupBox("What is inside a snapshot?")
        v2 = QVBoxLayout(g2)
        about = QLabel(
            "A snapshot is a complete copy of the project at that version: all source code, docs, screenshots, "
            "CI workflows, installer scripts <b>and this Release Publisher</b> (<code>publisher/</code> + "
            "<code>publish_release.py</code>) — so every version folder can publish the next release by itself.<br><br>"
            "Excluded from snapshots: <code>.git/</code>, <code>output/</code>, <code>build/</code>, cached "
            "<code>resources/llama-*/</code> runtimes, model files (<code>*.gguf</code>) and other generated files.<br><br>"
            "Snapshots stay on this computer: <code>/V[0-9]*/</code> is in <code>.gitignore</code>, so they are never "
            "pushed to GitHub. Publishing a new version creates <code>V&lt;new version&gt;/</code> automatically "
            "(toggle it in <b>Page Settings</b>)."
        )
        about.setWordWrap(True)
        about.setTextFormat(Qt.TextFormat.RichText)
        v2.addWidget(about)
        lay.addWidget(g2)
        lay.addStretch(1)
        return tab

    # ── settings <-> widgets ─────────────────────────────────────────────
    def _apply_settings_to_ui(self, s: dict) -> None:
        self.owner_edit.setText(str(s.get("owner", GITHUB_OWNER)))
        self.repo_edit.setText(str(s.get("repo", GITHUB_REPO)))
        self.branch_edit.setText(str(s.get("branch", "main")))
        self.desc_edit.setText(str(s.get("description", "")))
        self.homepage_edit.setText(str(s.get("homepage", "")))
        self.topics_edit.setText(str(s.get("topics", "")))
        self.draft_chk.setChecked(bool(s.get("draft")))
        self.prerelease_chk.setChecked(bool(s.get("prerelease")))
        self.latest_chk.setChecked(bool(s.get("make_latest", True)))
        self.snapshot_chk.setChecked(bool(s.get("save_snapshot", True)))
        self.metadata_chk.setChecked(bool(s.get("update_metadata", True)))
        self.wait_chk.setChecked(bool(s.get("wait_for_workflow", True)))
        self.overwrite_chk.setChecked(bool(s.get("overwrite_existing", False)))
        self.remember_chk.setChecked(bool(s.get("remember_token", False)))
        self.token_edit.setText(str(s.get("token", "") or ""))
        self.footer_edit.setPlainText(str(s.get("footer", DEFAULTS["footer"])))

        try:
            suggested = next_patch(APP_VERSION)
        except ReleaseError:
            suggested = APP_VERSION
        self.version_edit.setText(suggested)
        self._title_auto = True
        template = str(s.get("title_template") or DEFAULT_TITLE_TEMPLATE)
        self.title_edit.setText(template.replace("{version}", suggested))
        notes = str(s.get("last_notes") or "").strip() or str(s.get("notes_template") or DEFAULTS["notes_template"])
        self.notes_edit.setPlainText(notes)
        self._refresh_dynamic()

    def collect_settings(self) -> dict:
        s = dict(self.settings)
        s.update(
            {
                "owner": self.owner_edit.text().strip(),
                "repo": self.repo_edit.text().strip(),
                "branch": self.branch_edit.text().strip() or "main",
                "description": self.desc_edit.text().strip(),
                "homepage": self.homepage_edit.text().strip(),
                "topics": self.topics_edit.text().strip(),
                "draft": self.draft_chk.isChecked(),
                "prerelease": self.prerelease_chk.isChecked(),
                "make_latest": self.latest_chk.isChecked(),
                "save_snapshot": self.snapshot_chk.isChecked(),
                "update_metadata": self.metadata_chk.isChecked(),
                "wait_for_workflow": self.wait_chk.isChecked(),
                "overwrite_existing": self.overwrite_chk.isChecked(),
                "remember_token": self.remember_chk.isChecked(),
                "token": self.token_edit.text().strip() if self.remember_chk.isChecked() else "",
                "footer": self.footer_edit.toPlainText(),
                "last_notes": self.notes_edit.toPlainText(),
                "last_version": self.version_edit.text().strip(),
                "last_title": self.title_edit.text().strip(),
            }
        )
        return s

    def _save_settings(self) -> None:
        self.settings = self.collect_settings()
        save_settings(self.settings)

    # ── signals ──────────────────────────────────────────────────────────
    def _connect_signals(self) -> None:
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._refresh_preview)
        for edit in (self.notes_edit, self.footer_edit):
            edit.textChanged.connect(self._preview_timer.start)
        self.title_edit.textEdited.connect(self._on_title_edited)
        self.title_edit.textChanged.connect(self._preview_timer.start)
        self.version_edit.textChanged.connect(self._on_version_changed)
        self.owner_edit.textChanged.connect(self._preview_timer.start)
        self.repo_edit.textChanged.connect(self._preview_timer.start)

        self.next_btn.clicked.connect(self._on_next_patch)
        self.insert_btn.clicked.connect(self._on_insert_section)
        self.load_changelog_btn.clicked.connect(self._on_load_changelog)
        self.template_btn.clicked.connect(self._on_reset_template)

        self.show_token_chk.toggled.connect(
            lambda on: self.token_edit.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        )
        self.gh_token_btn.clicked.connect(self._on_use_gh_token)
        self.test_btn.clicked.connect(self._on_test_connection)

        self.snapshot_now_btn.clicked.connect(self._on_snapshot_now)
        self.open_folder_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root))))

        self.publish_btn.clicked.connect(self._on_publish)
        self.open_btn.clicked.connect(self._on_open_release)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.access_btn.clicked.connect(self._on_access_toggle)
        self.releases_refresh_btn.clicked.connect(lambda: self._refresh_access_tab(force=True))
        self.releases_open_btn.clicked.connect(self._on_open_selected_release)
        self.releases_table.cellDoubleClicked.connect(lambda _r, _c: self._on_open_selected_release())
        self.releases_table.itemSelectionChanged.connect(self._on_release_selection_changed)

    # ── small slots ──────────────────────────────────────────────────────
    def _on_title_edited(self, _text: str) -> None:
        self._title_auto = False

    def _on_next_patch(self) -> None:
        current = self.version_edit.text().strip().lstrip("vV") or APP_VERSION
        try:
            self.version_edit.setText(next_patch(current))
        except ReleaseError as exc:
            QMessageBox.warning(self, "Version", str(exc))

    def _on_version_changed(self, _text: str) -> None:
        if self._title_auto:
            raw = self.version_edit.text().strip().lstrip("vV")
            template = str(self.settings.get("title_template") or DEFAULT_TITLE_TEMPLATE)
            self.title_edit.blockSignals(True)
            self.title_edit.setText(template.replace("{version}", raw or "{version}"))
            self.title_edit.blockSignals(False)
        self._refresh_dynamic()
        self._preview_timer.start()

    def _refresh_dynamic(self) -> None:
        raw = self.version_edit.text().strip().lstrip("vV")
        if TAG_RE.match(raw):
            self.tag_label.setText(f"v{raw}")
            self.snap_info.setText(
                f"Project folder: {self.root}\n"
                f"Current project version: v{APP_VERSION}   →   snapshot target: {self.root / ('V' + APP_VERSION)}\n"
                f"Next release version: v{raw}   →   its snapshot will be saved as {self.root / ('V' + raw)}"
            )
        else:
            self.tag_label.setText("invalid version")
            self.snap_info.setText(
                f"Project folder: {self.root}\nCurrent project version: v{APP_VERSION}   →   snapshot: "
                f"{self.root / ('V' + APP_VERSION)}\nEnter a valid MAJOR.MINOR.PATCH version to see the next snapshot path."
            )

    def _refresh_preview(self) -> None:
        version = self.version_edit.text().strip().lstrip("vV") or "0.0.0"
        title = self.title_edit.text().strip() or f"{APP_NAME} v{version}"
        body = compose_release_body(
            self.notes_edit.toPlainText(),
            self.footer_edit.toPlainText(),
            version=version,
            owner=self.owner_edit.text().strip(),
            repo=self.repo_edit.text().strip(),
        )
        self.preview.setMarkdown(f"# {title}\n\n{body}")

    def _on_insert_section(self) -> None:
        section = self.section_combo.currentText()
        cursor = self.notes_edit.textCursor()
        text = self.notes_edit.toPlainText()
        prefix = "" if (not text or text.endswith("\n\n")) else ("\n" if text.endswith("\n") else "\n\n")
        cursor.insertText(f"{prefix}### {section}\n\n- ")
        self.notes_edit.setTextCursor(cursor)
        self.notes_edit.setFocus()

    def _on_load_changelog(self) -> None:
        try:
            version = normalize_version_input(self.version_edit.text())
        except ReleaseError as exc:
            QMessageBox.warning(self, "Load from CHANGELOG", str(exc))
            return
        path = self.root / "CHANGELOG.md"
        section = extract_changelog_section(path.read_text(encoding="utf-8"), version) if path.is_file() else ""
        if not section:
            QMessageBox.information(
                self, "Load from CHANGELOG", f"CHANGELOG.md has no section for v{version} yet.\nWrite the notes below — they will be added to CHANGELOG.md when you publish."
            )
            return
        self.notes_edit.setPlainText(section)
        self._append_log(f"Loaded release notes for v{version} from CHANGELOG.md")

    def _on_reset_template(self) -> None:
        self.notes_edit.setPlainText(str(self.settings.get("notes_template") or DEFAULTS["notes_template"]))
        self._append_log("Release notes reset to the template.")

    def _on_use_gh_token(self) -> None:
        token = gh_auth_token()
        if not token:
            QMessageBox.warning(
                self,
                "GitHub CLI",
                "No GitHub CLI login was found.\n\nRun 'gh auth login' in a terminal, or paste a personal access token above.",
            )
            return
        self.token_edit.setText(token)
        self._append_log("Token loaded from the GitHub CLI login (gh auth token).")

    def _on_test_connection(self) -> None:
        if self._auth_worker is not None and self._auth_worker.isRunning():
            return
        token, source = resolve_token(self.token_edit.text())
        if not token:
            self._set_auth_label("✗ No token found. Paste a token above or run 'gh auth login'.", ok=False)
            return
        owner = self.owner_edit.text().strip()
        repo = self.repo_edit.text().strip()
        self.test_btn.setEnabled(False)
        self._set_auth_label(f"Checking {owner}/{repo} using the token from: {source} …", ok=True)
        self._auth_worker = AuthThread(token, owner, repo, self)
        self._auth_worker.done.connect(self._on_auth_done)
        self._auth_worker.start()

    def _on_auth_done(self, ok: bool, message: str) -> None:
        self.test_btn.setEnabled(True)
        self._set_auth_label(message, ok=ok)
        self._append_log(message.replace("\n", " | "))

    def _set_auth_label(self, text: str, ok: bool) -> None:
        color = "#a6e3a1" if ok else "#f38ba8"
        self.auth_label.setStyleSheet(f"color: {color};")

    # ── Releases & Access tab ────────────────────────────────────────────
    def _on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.snapshot_tab:
            self._refresh_snapshot_tab()
        elif widget is self.access_tab:
            self._refresh_access_tab()

    def _refresh_access_tab(self, force: bool = False) -> None:
        """Ask GitHub for the repository visibility and the full release list."""
        worker = self._access_refresh_worker
        if worker is not None and worker.isRunning():
            return
        token, _source = resolve_token(self.token_edit.text())
        owner = self.owner_edit.text().strip()
        repo = self.repo_edit.text().strip()
        if not token or not owner or not repo:
            self.access_state_label.setText(
                "A GitHub token is needed to read the repository state — open the GitHub Account tab, "
                "paste a token or use the GitHub CLI login."
            )
            self.releases_info.setText("Releases unavailable without a token.")
            self.access_btn.setEnabled(False)
            return
        self.releases_refresh_btn.setEnabled(False)
        self.releases_info.setText(f"Loading releases of {owner}/{repo} from GitHub …")
        self._access_refresh_worker = AccessRefreshThread(token, owner, repo, self)
        self._access_refresh_worker.done.connect(self._on_access_refreshed)
        self._access_refresh_worker.start()

    def _on_access_refreshed(self, ok: bool, info: object, releases: object, error: str) -> None:
        self.releases_refresh_btn.setEnabled(True)
        if not ok:
            self._repo_info = None
            self._repo_private = None
            self.access_state_label.setText(f"Could not read the repository state: {error}")
            self.access_state_label.setStyleSheet("color: #f9e2af;")
            self.releases_info.setText("Releases could not be loaded — press Refresh to try again.")
            self.access_btn.setEnabled(False)
            return
        self._repo_info = info if isinstance(info, dict) else {}
        self._releases = [r for r in (releases or []) if isinstance(r, dict)]
        private = bool(self._repo_info.get("private"))
        self._set_access_visual(private)
        self._fill_releases_table()

    def _set_access_visual(self, private: bool) -> None:
        self._repo_private = private
        btn = self.access_btn
        if private:
            self.access_state_label.setText(
                "🔒 OFFLINE — nothing is public right now: source code, releases, installer downloads, "
                "issues and wiki are hidden from everyone."
            )
            self.access_state_label.setStyleSheet("color: #f38ba8;")
            btn.setText("Make everything public again")
            btn.setObjectName("primary")
            btn.setToolTip("Undo the offline switch: make the repository public again and re-enable GitHub Pages")
        else:
            self.access_state_label.setText(
                "🌍 PUBLIC — the repository, source code, releases and installer downloads are visible to everyone."
            )
            self.access_state_label.setStyleSheet("color: #a6e3a1;")
            btn.setText("Take everything offline (hide from public)")
            btn.setObjectName("danger")
            btn.setToolTip("Hide the whole project: make the repository private and unpublish GitHub Pages")
        btn.setEnabled(True)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        # remember the live state in the settings file
        stored = dict(self.settings.get("offline_state") or {})
        if bool(stored.get("active")) != private:
            stored["active"] = private
            self.settings["offline_state"] = stored
            save_settings(self.collect_settings())

    def _fill_releases_table(self) -> None:
        table = self.releases_table
        table.blockSignals(True)
        table.setRowCount(0)
        rows = self._releases
        # GitHub lists releases newest first; the first published one is "Latest"
        latest_id = None
        for rel in rows:
            if not rel.get("draft") and not rel.get("prerelease"):
                latest_id = rel.get("id")
                break
        status_colors = {
            "Latest": "#a6e3a1",
            "Published": "#89b4fa",
            "Pre-release": "#f9e2af",
            "Draft": "#939ab7",
        }
        for rel in rows:
            row = table.rowCount()
            table.insertRow(row)
            tag = str(rel.get("tag_name") or "")
            title = str(rel.get("name") or tag)
            status = release_status_label(rel, latest_id)
            published = str(rel.get("published_at") or rel.get("created_at") or "")[:10]
            assets = rel.get("assets") or []
            asset_text = f"{len(assets)} file" + ("s" if len(assets) != 1 else "")
            if release_has_installer_asset(rel):
                asset_text += " · installer ✓"
            values = (tag, title, status, published, asset_text)
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, str(rel.get("html_url") or ""))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                elif col == 2:
                    item.setForeground(QColor(status_colors.get(status, "#cad3f5")))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(row, col, item)
        table.blockSignals(False)
        self.releases_open_btn.setEnabled(False)
        if rows:
            table.selectRow(0)
            self.releases_open_btn.setEnabled(True)
        visibility = "private (offline)" if self._repo_private else "public"
        name = f"{self.owner_edit.text().strip()}/{self.repo_edit.text().strip()}"
        if rows:
            self.releases_info.setText(
                f"{len(rows)} release" + ("s" if len(rows) != 1 else "") + f" in {name} · repository is {visibility} — double-click a row to open it"
            )
        else:
            self.releases_info.setText(f"No releases yet in {name} · repository is {visibility}")

    def _on_release_selection_changed(self) -> None:
        self.releases_open_btn.setEnabled(self.releases_table.currentRow() >= 0)

    def _on_open_selected_release(self) -> None:
        row = self.releases_table.currentRow()
        if row < 0:
            return
        item = self.releases_table.item(row, 0)
        url = str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _on_access_toggle(self) -> None:
        worker = self._access_worker
        if worker is not None and worker.isRunning():
            return
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "Release in progress", "Wait for the release that is being published to finish first.")
            return
        token, source = resolve_token(self.token_edit.text())
        if not token:
            QMessageBox.warning(
                self,
                "GitHub token required",
                "No GitHub token was found.\n\nOpen the GitHub Account tab, paste a personal access token, "
                "or log in with the GitHub CLI (gh auth login).",
            )
            self.tabs.setCurrentIndex(2)
            return
        owner = self.owner_edit.text().strip()
        repo = self.repo_edit.text().strip()
        if not owner or not repo:
            QMessageBox.warning(self, "Release Publisher", "Repository owner and name are required.")
            self.tabs.setCurrentIndex(1)
            return
        go_offline = self._repo_private is not True
        target = f"{owner}/{repo}"
        if go_offline:
            summary = (
                f"Take EVERYTHING of {target} offline?\n\n"
                "• Repository → PRIVATE: source code, all releases, installer downloads, changelog, issues and wiki "
                "become hidden from the public.\n"
                "• GitHub Pages is unpublished if it was enabled.\n"
                "• Installed DevRoom copies simply stop receiving updates while offline (no errors, no popups).\n\n"
                "You can bring everything back with one click at any time using “Make everything public again”."
            )
            confirm_text = "Take everything offline"
        else:
            state = self.settings.get("offline_state") or {}
            was_private = bool(state.get("was_private", False))
            if was_private:
                summary = (
                    f"Restore {target}?\n\nThe repository was already private before it was taken offline, so it "
                    "stays private. GitHub Pages is re-enabled if it was on before."
                )
            else:
                summary = (
                    f"Make {target} PUBLIC again?\n\n"
                    "• Repository → PUBLIC: source code, all releases and installer downloads become visible to "
                    "everyone again.\n"
                    "• GitHub Pages is re-enabled if it was on before.\n"
                    "• Installed DevRoom copies will see the latest release again on their next start."
                )
            confirm_text = "Make everything public again"
        answer = QMessageBox.question(
            self,
            "Public access",
            summary,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self._set_access_busy(True)
        self.access_btn.setText("Working …")
        self._append_log("")
        self._append_log(f"═══ Public access: {'TAKE OFFLINE' if go_offline else 'MAKE PUBLIC'} → {target} ({time.strftime('%H:%M:%S')}) ═══")
        state = dict(self.settings.get("offline_state") or {})
        self._access_worker = AccessToggleThread(token, owner, repo, go_offline, state, self)
        self._access_worker.log.connect(self._on_access_log)
        self._access_worker.succeeded.connect(self._on_access_toggled)
        self._access_worker.failed.connect(self._on_access_failed)
        self._access_worker.start()

    def _set_access_busy(self, busy: bool) -> None:
        self.access_btn.setEnabled(not busy)
        self.releases_refresh_btn.setEnabled(not busy)
        self.publish_btn.setEnabled(not busy)
        self.snapshot_now_btn.setEnabled(not busy)
        if busy:
            self.progress.setVisible(True)
            self.status_label.setText("Updating public access …")

    def _on_access_log(self, message: str) -> None:
        self._append_log(message)
        first = message.splitlines()[0] if message else ""
        if first:
            self.status_label.setText(first if len(first) <= 110 else first[:107] + "…")

    def _on_access_toggled(self, result: dict) -> None:
        state = dict(self.settings.get("offline_state") or {})
        state.update(result)
        self.settings["offline_state"] = state
        save_settings(self.collect_settings())
        active = bool(result.get("active"))
        self._set_access_busy(False)
        self.progress.setVisible(False)
        self.status_label.setText(
            "Everything is offline — hidden from the public ✓" if active else "Everything is public again ✓"
        )
        if active:
            text = (
                "The project is now OFFLINE.\n\n"
                "The repository is private: source code, releases and installer downloads are hidden from everyone. "
                "GitHub Pages is unpublished if it was on."
            )
        else:
            text = (
                "The project is PUBLIC again.\n\n"
                "Source code, releases and installer downloads are visible to everyone"
                + (" (the repository was already private before, so it stays private)." if result.get("was_private") else ".")
            )
        self._refresh_access_tab()
        QMessageBox.information(self, "Public access", text)

    def _on_access_failed(self, message: str) -> None:
        self._set_access_busy(False)
        self.progress.setVisible(False)
        self.status_label.setText("Public access switch failed ✗")
        self._append_log("ERROR: " + message.replace("\n", "\n       "))
        if self._repo_private is not None:
            self._set_access_visual(self._repo_private)
        else:
            self.access_btn.setEnabled(True)
        QMessageBox.critical(self, "Public access", message)

    # ── snapshot tab ─────────────────────────────────────────────────────
    def _refresh_snapshot_tab(self) -> None:
        snaps = list_snapshots(self.root)
        if snaps:
            parts = []
            for p in snaps:
                try:
                    count = sum(1 for _ in p.rglob("*"))
                except OSError:
                    count = 0
                parts.append(f"{p.name}/ ({count:,} items)")
            self.snap_list.setText("Existing snapshots: " + "  ·  ".join(parts))
        else:
            self.snap_list.setText("No snapshots yet — press the button above to create V" + APP_VERSION + "/.")
        try:
            from publisher.toolchain import find_git, find_gh

            git = find_git() or "NOT FOUND"
            gh = find_gh() or "NOT FOUND"
            self.git_label.setText(f"git: {git}\ngh: {gh}")
        except Exception:  # noqa: BLE001
            pass

    def _on_snapshot_now(self) -> None:
        target = self.root / f"V{APP_VERSION}"
        if target.exists():
            answer = QMessageBox.question(
                self,
                "Replace snapshot?",
                f"{target.name}/ already exists.\nReplace it with a fresh copy of the current project (v{APP_VERSION})?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            path = snapshot_project(self.root, APP_VERSION)
        except Exception as exc:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Snapshot failed", str(exc))
            return
        QApplication.restoreOverrideCursor()
        files = [p for p in path.rglob("*") if p.is_file()]
        size_mb = sum(p.stat().st_size for p in files) / (1024 * 1024)
        self._append_log(f"Snapshot saved: {path.name}/ ({len(files)} files, {size_mb:.1f} MB) — includes publisher/")
        self.status_label.setText(f"Snapshot {path.name} saved.")
        self._refresh_snapshot_tab()

    # ── publishing ───────────────────────────────────────────────────────
    def _append_log(self, message: str) -> None:
        self.log_box.appendPlainText(message)
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _set_busy(self, busy: bool) -> None:
        self.publish_btn.setEnabled(not busy)
        self.snapshot_now_btn.setEnabled(not busy)
        self.access_btn.setEnabled(not busy and self._repo_private is not None)
        self.releases_refresh_btn.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.status_label.setText("Working …")

    def _on_publish(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        try:
            version = normalize_version_input(self.version_edit.text())
        except ReleaseError as exc:
            QMessageBox.warning(self, "Release Publisher", str(exc))
            self.tabs.setCurrentIndex(1)
            return
        title = self.title_edit.text().strip()
        notes = self.notes_edit.toPlainText().strip()
        if not notes:
            QMessageBox.warning(self, "Release Publisher", "Write the release notes (the text of the release page) first.")
            self.tabs.setCurrentIndex(0)
            return
        if not title:
            QMessageBox.warning(self, "Release Publisher", "The release title is empty.")
            self.tabs.setCurrentIndex(0)
            return
        owner = self.owner_edit.text().strip()
        repo = self.repo_edit.text().strip()
        if not owner or not repo:
            QMessageBox.warning(self, "Release Publisher", "Repository owner and name are required.")
            self.tabs.setCurrentIndex(1)
            return
        token, source = resolve_token(self.token_edit.text())
        if not token:
            QMessageBox.warning(
                self,
                "GitHub token required",
                "No GitHub token was found.\n\nOpen the GitHub Account tab, paste a personal access token, "
                "or log in with the GitHub CLI (gh auth login).",
            )
            self.tabs.setCurrentIndex(2)
            return
        self._save_settings()

        summary = [
            f"Publish DevRoom v{version}  (tag v{version})",
            "",
            f"Repository : {owner}/{repo}  ·  branch {self.branch_edit.text().strip() or 'main'}",
            f"Title      : {title}",
            f"Token from : {source}",
            f"Notes      : {len(notes):,} characters",
            "",
            "This will:",
            "  1. bump app/version.py and add the CHANGELOG.md section",
            (f"  2. save a full project snapshot to {self.root / ('V' + version)}" if self.snapshot_chk.isChecked() else "  2. skip the project snapshot"),
            "  3. commit, push and tag the release",
            ("  4. wait for the GitHub Actions build (installer + checksums.txt)" if self.wait_chk.isChecked() else "  4. NOT wait for the GitHub Actions build"),
            "  5. write the release page texts, flags and repository settings on GitHub",
        ]
        if self.overwrite_chk.isChecked():
            summary += ["", "⚠ Existing tag/release will be overwritten (CI re-run)."]
        answer = QMessageBox.question(
            self, "Publish release", "\n".join(summary), QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        request = ReleaseRequest(
            root=self.root,
            version=version,
            title=title,
            notes=self.notes_edit.toPlainText(),
            footer=self.footer_edit.toPlainText(),
            owner=owner,
            repo=repo,
            token=token,
            branch=self.branch_edit.text().strip() or "main",
            draft=self.draft_chk.isChecked(),
            prerelease=self.prerelease_chk.isChecked(),
            make_latest=self.latest_chk.isChecked(),
            save_snapshot=self.snapshot_chk.isChecked(),
            update_metadata=self.metadata_chk.isChecked(),
            description=self.desc_edit.text().strip(),
            homepage=self.homepage_edit.text().strip(),
            topics=parse_topics(self.topics_edit.text()),
            overwrite_existing=self.overwrite_chk.isChecked(),
            wait_for_workflow=self.wait_chk.isChecked(),
        )

        self._append_log("")
        self._append_log(f"═══ Publishing DevRoom v{version} → {owner}/{repo} ({time.strftime('%H:%M:%S')}) ═══")
        self._set_busy(True)
        self.open_btn.setEnabled(False)
        self._worker = PublishThread(request, self)
        self._worker.log.connect(self._on_worker_log)
        self._worker.succeeded.connect(self._on_publish_ok)
        self._worker.failed.connect(self._on_publish_failed)
        self._worker.start()

    def _on_worker_log(self, message: str) -> None:
        self._append_log(message)
        first_line = message.splitlines()[0] if message else ""
        if first_line:
            self.status_label.setText(first_line if len(first_line) <= 110 else first_line[:107] + "…")

    def _on_publish_ok(self, result: dict) -> None:
        self._set_busy(False)
        self._release_url = str(result.get("release_url") or "")
        self.open_btn.setEnabled(bool(self._release_url))
        self.status_label.setText(f"Release {result.get('tag')} published ✓")
        # remember the notes for the next version
        try:
            s = self.collect_settings()
            s["last_version"] = next_patch(str(result.get("version") or APP_VERSION))
            s["last_title"] = f"{APP_NAME} v{s['last_version']}"
            s["overwrite_existing"] = False
            s["last_notes"] = ""
            save_settings(s)
            self.settings = s
        except Exception:  # noqa: BLE001
            pass
        lines = [f"DevRoom {result.get('tag')} was published successfully.", ""]
        if result.get("release_url"):
            lines.append(f"Release page: {result['release_url']}")
        if result.get("run_url"):
            lines.append(f"Build run:    {result['run_url']}")
        if result.get("snapshot"):
            lines.append(f"Snapshot:     {result['snapshot']}")
        lines += ["", "Installed DevRoom copies will pick this release up silently on their next start/exit."]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Release published")
        box.setText("\n".join(lines))
        open_btn = box.addButton("Open release page", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn:
            self._on_open_release()

    def _on_publish_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_label.setText("Release failed ✗")
        self._append_log("ERROR: " + message.replace("\n", "\n       "))
        QMessageBox.critical(self, "Release failed", message)

    def _on_open_release(self) -> None:
        if self._release_url:
            QDesktopServices.openUrl(QUrl(self._release_url))

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self, "Release in progress", "A release is being published right now.\nPlease wait until it finishes before closing the publisher."
            )
            event.ignore()
            return
        if self._access_worker is not None and self._access_worker.isRunning():
            QMessageBox.information(
                self, "Public access", "The public-access switch is still being applied.\nPlease wait a moment before closing."
            )
            event.ignore()
            return
        try:
            self._save_settings()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)


# ── application entry ────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    # Allow running from any working directory (e.g. double-clicking the .bat / from V0.0.1/).
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName(f"{APP_NAME} Release Publisher")
    app.setOrganizationName(APP_NAME)
    try:
        from ui.theme_manager import apply_theme

        theme = "dark"
        try:
            from app.config import get_config

            theme = "light" if str(get_config().get("theme", "dark")).lower() == "light" else "dark"
        except Exception:  # noqa: BLE001
            pass
        apply_theme(app, theme, touch=False)
        app.setStyleSheet(app.styleSheet() + extra_qss(theme))
    except Exception:  # noqa: BLE001 — the publisher must still start without the theme
        pass
    window = PublisherWindow(ROOT)
    window.show()
    if len(argv) > 1 and argv[1] in ("--check", "--smoke"):
        # Used by tests: start the event loop briefly, then close.
        QTimer.singleShot(400, window.close)
        QTimer.singleShot(700, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
