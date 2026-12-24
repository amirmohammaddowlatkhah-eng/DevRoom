"""Visual language for the standalone Agent workspace.

The Agent workspace owns its palette and stylesheet. Styles are applied to the
``AgentWorkspace`` root only, so they cannot leak into the IDE (and the IDE's
global theme cannot leak into Agent panels except where we intentionally match
its scrollbars/tooltips). Colours are tuned to sit beside the IDE's Macchiato
theme while giving Agent a distinct, calmer identity.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import QWidget


@dataclass(frozen=True, slots=True)
class AgentPalette:
    canvas: str = "#11131f"
    canvas_deep: str = "#0c0e18"
    sidebar: str = "#151828"
    surface: str = "#191d2f"
    surface_raised: str = "#1f2439"
    surface_hover: str = "#222941"
    border: str = "#262d45"
    border_strong: str = "#364160"
    text: str = "#e6ecff"
    text_secondary: str = "#b9c3e2"
    text_muted: str = "#8792b4"
    text_faint: str = "#667094"
    accent: str = "#8ab4f8"
    accent_hover: str = "#a9c8ff"
    accent_pressed: str = "#779fe6"
    accent_ink: str = "#0e1322"
    accent_soft: str = "#1d2742"
    accent_border: str = "#34466f"
    teal: str = "#7fd6c2"
    violet: str = "#c6a0f6"
    amber: str = "#f5c27a"
    red: str = "#ed8796"
    green: str = "#a6da95"
    user_bubble: str = "#26314f"
    user_bubble_border: str = "#3a4870"


PALETTE = AgentPalette()


AGENT_QSS = """
/* ─── Root & resets ─────────────────────────────────────────── */
QWidget#agentRoot {
    background-color: #11131f;
    color: #e6ecff;
}
#agentRoot QLabel {
    background: transparent;
    color: #e6ecff;
}
#agentRoot QToolTip {
    background-color: #1b2034;
    color: #dbe4ff;
    border: 1px solid #3a4569;
    border-radius: 6px;
    padding: 6px 9px;
}

/* ─── Splitters ─────────────────────────────────────────────── */
QSplitter#agentSplitter {
    background-color: #11131f;
}
QSplitter#agentSplitter::handle {
    background-color: #222840;
}
QSplitter#agentSplitter::handle:hover {
    background-color: #4a5d91;
}
QSplitter#agentSplitter::handle:horizontal {
    width: 1px;
}

/* ─── Sidebar ───────────────────────────────────────────────── */
QFrame#agentSidebar {
    background-color: #151828;
    border: none;
}
QLabel#sidebarTitle {
    color: #f1f4ff;
    font-size: 18px;
    font-weight: 700;
}
QLabel#sidebarSubtitle {
    color: #7e88ab;
    font-size: 11px;
}
QLabel#betaBadge {
    background-color: #1d2742;
    border: 1px solid #30416b;
    border-radius: 8px;
    color: #9ebcf4;
    font-size: 9px;
    font-weight: 700;
    padding: 2px 7px;
}
QPushButton#newTaskButton {
    background-color: #8ab4f8;
    color: #0e1322;
    border: none;
    border-radius: 10px;
    padding: 9px 14px;
    font-size: 13px;
    font-weight: 700;
    text-align: center;
}
QPushButton#newTaskButton:hover {
    background-color: #a9c8ff;
}
QPushButton#newTaskButton:pressed {
    background-color: #779fe6;
}
QPushButton#newTaskButton:focus {
    border: 1px solid #e3edff;
}
QLineEdit#agentSearch {
    background-color: #1a1e31;
    color: #dfe6fb;
    border: 1px solid #272f48;
    border-radius: 9px;
    padding: 7px 10px;
    font-size: 12px;
    selection-background-color: #3c5792;
    selection-color: #ffffff;
}
QLineEdit#agentSearch:hover {
    border-color: #34405f;
}
QLineEdit#agentSearch:focus {
    border-color: #4a63a3;
    background-color: #1b2136;
}
QLabel#sidebarSectionLabel {
    color: #6f7a9e;
    font-size: 10px;
    font-weight: 700;
}
QLabel#sidebarCount {
    color: #6f7a9e;
    font-size: 10px;
    font-weight: 600;
}
QScrollArea#conversationScroll {
    background: transparent;
    border: none;
}
QWidget#conversationListContent {
    background: transparent;
}
QLabel#listEmptyTitle {
    color: #9aa6c9;
    font-size: 12px;
    font-weight: 600;
}
QLabel#listEmptyBody {
    color: #6d789b;
    font-size: 11px;
}
QFrame#conversationRow {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 11px;
}
QFrame#conversationRow:hover {
    background-color: #1a1f33;
    border: 1px solid #262f49;
}
QFrame#conversationRow[selected="true"] {
    background-color: #1d2641;
    border: 1px solid #33446e;
}
QLabel#rowTitle {
    color: #cdd6f4;
    font-size: 12.5px;
    font-weight: 600;
}
QFrame#conversationRow[selected="true"] QLabel#rowTitle {
    color: #ffffff;
}
QLabel#rowPreview {
    color: #7d88ab;
    font-size: 11px;
}
QLabel#rowTime {
    color: #667194;
    font-size: 10px;
    font-weight: 600;
}
QLabel#rowRunningDot {
    color: #8ab4f8;
    font-size: 13px;
    font-weight: 700;
}
QLabel#rowPin {
    color: #8ab4f8;
    font-size: 10px;
}
QPushButton#rowAction {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 3px;
}
QPushButton#rowAction:hover {
    background-color: #2a3352;
}

/* Workspace + runtime footer */
QFrame#workspaceCard {
    background-color: #1a1e31;
    border: 1px solid #28304a;
    border-radius: 12px;
}
QLabel#workspaceEyebrow {
    color: #7480a4;
    font-size: 9.5px;
    font-weight: 700;
}
QLabel#workspaceName {
    color: #e5ebff;
    font-size: 12px;
    font-weight: 600;
}
QLabel#workspacePath {
    color: #7b86a9;
    font-size: 10.5px;
}
QPushButton#linkButton {
    background: transparent;
    border: none;
    color: #8ab4f8;
    font-size: 11px;
    font-weight: 700;
    padding: 3px 4px;
    text-align: left;
}
QPushButton#linkButton:hover {
    color: #b9d3ff;
}
QPushButton#linkButton:pressed {
    color: #779fe6;
}
QLabel#runtimeText {
    color: #8792b4;
    font-size: 11px;
    font-weight: 500;
}

/* ─── Header ────────────────────────────────────────────────── */
QFrame#agentHeader {
    background-color: #11131f;
    border: none;
    border-bottom: 1px solid #222840;
}
QLabel#headerTitle {
    color: #f2f5ff;
    font-size: 16px;
    font-weight: 700;
}
QLineEdit#headerTitleEdit {
    background-color: #1a1f33;
    color: #f2f5ff;
    border: 1px solid #4a63a3;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 16px;
    font-weight: 600;
    selection-background-color: #3c5792;
}
QLabel#headerSubtitle {
    color: #808bad;
    font-size: 11px;
}
QLabel#runtimePill {
    background-color: #191e31;
    color: #bcc7e7;
    border: 1px solid #2b3552;
    border-radius: 14px;
    padding: 5px 11px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#iconButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px;
}
QPushButton#iconButton:hover {
    background-color: #1a2034;
    border: 1px solid #2a3452;
}
QPushButton#iconButton:pressed {
    background-color: #222b47;
}
QPushButton#iconButton[active="true"] {
    background-color: #1c2540;
    border: 1px solid #33446e;
}
QPushButton#iconButton:focus {
    border: 1px solid #4a63a3;
}

/* ─── Transcript ────────────────────────────────────────────── */
QWidget#chatCanvas {
    background-color: #11131f;
}
QScrollArea#chatScroll {
    background: transparent;
    border: none;
}
QWidget#chatContent {
    background: transparent;
}
QWidget#emptyState {
    background: transparent;
}
QLabel#emptyEyebrow {
    color: #8ab4f8;
    font-size: 10px;
    font-weight: 700;
}
QLabel#emptyTitle {
    color: #f3f6ff;
    font-size: 26px;
    font-weight: 700;
}
QLabel#emptySubtitle {
    color: #909bbd;
    font-size: 13px;
}
QPushButton#suggestionCard {
    background-color: #171b2c;
    border: 1px solid #272f49;
    border-radius: 14px;
    padding: 0px;
    text-align: left;
}
QPushButton#suggestionCard:hover {
    background-color: #1c2338;
    border: 1px solid #45598f;
}
QPushButton#suggestionCard:pressed {
    background-color: #222b46;
}
QPushButton#suggestionCard:focus {
    border: 1px solid #5a73b5;
}
QLabel#suggestionIcon {
    background-color: #1e2740;
    border: 1px solid #2e3b5e;
    border-radius: 10px;
}
QLabel#suggestionTitle {
    color: #e7edff;
    font-size: 12.5px;
    font-weight: 600;
}
QLabel#suggestionDesc {
    color: #7f8bae;
    font-size: 11px;
}
QLabel#emptyFootnote {
    color: #677295;
    font-size: 10.5px;
}
QFrame#messageRow {
    background: transparent;
    border: none;
}
QFrame#userBubble {
    background-color: #26314f;
    border: 1px solid #3a4870;
    border-radius: 16px;
}
QLabel#userText {
    color: #eef3ff;
    font-size: 13px;
    background: transparent;
    selection-background-color: #4a69a8;
    selection-color: #ffffff;
}
QFrame#assistantAvatar {
    background: transparent;
    border: none;
}
QLabel#assistantName {
    color: #edf2ff;
    font-size: 12px;
    font-weight: 700;
}
QLabel#assistantMeta {
    color: #7d88ab;
    font-size: 10.5px;
}
QLabel#assistantText {
    color: #d9e1f8;
    font-size: 13px;
    background: transparent;
    selection-background-color: #3c5792;
    selection-color: #ffffff;
}
QLabel#runBadge {
    font-size: 10px;
    font-weight: 700;
    border-radius: 7px;
    padding: 1px 6px;
}
QLabel#runBadge[tone="running"] {
    color: #a9c8ff;
    background-color: #1d2b4c;
}
QLabel#runBadge[tone="succeeded"] {
    color: #8fe0cd;
    background-color: #17302f;
}
QLabel#runBadge[tone="cancelled"] {
    color: #f5c27a;
    background-color: #342b1d;
}
QLabel#runBadge[tone="failed"] {
    color: #ff9db0;
    background-color: #3a202b;
}
QFrame#errorBox {
    background-color: #2a1a24;
    border: 1px solid #5a2d40;
    border-radius: 10px;
}
QLabel#errorText {
    color: #f3b5c5;
    font-size: 12px;
}
QFrame#cancelledBox {
    background-color: #252235;
    border: 1px solid #46406a;
    border-radius: 10px;
}
QLabel#cancelledText {
    color: #c9c3e6;
    font-size: 12px;
}
QFrame#codeBlock {
    background-color: #0c0f1b;
    border: 1px solid #242c45;
    border-radius: 10px;
}
QFrame#codeHeader {
    background-color: #121627;
    border: none;
    border-bottom: 1px solid #242c45;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
}
QLabel#codeLang {
    color: #8ab4f8;
    font-size: 10px;
    font-weight: 700;
}
QPushButton#codeCopyButton {
    background: transparent;
    border: none;
    color: #8b96b9;
    font-size: 10.5px;
    font-weight: 600;
    padding: 3px 6px;
    border-radius: 5px;
}
QPushButton#codeCopyButton:hover {
    background-color: #1f263d;
    color: #d7e4ff;
}
QPlainTextEdit#codeText {
    background-color: #0c0f1b;
    color: #d7e2ff;
    border: none;
    border-bottom-left-radius: 10px;
    border-bottom-right-radius: 10px;
    padding: 10px 12px;
    font-family: "Cascadia Code", "JetBrains Mono", "Consolas", monospace;
    font-size: 12px;
    selection-background-color: #385288;
    selection-color: #ffffff;
}

/* ─── Composer ──────────────────────────────────────────────── */
QWidget#composerArea {
    background-color: #11131f;
}
QFrame#composerCard {
    background-color: #181c2e;
    border: 1px solid #2b3552;
    border-radius: 16px;
}
QFrame#composerCard[focused="true"] {
    border: 1px solid #4a63a3;
    background-color: #191e31;
}
QPlainTextEdit#composerInput {
    background: transparent;
    color: #e9eeff;
    border: none;
    border-radius: 0px;
    padding: 0px;
    font-size: 13px;
    selection-background-color: #3c5792;
    selection-color: #ffffff;
}
QPushButton#sendButton {
    background-color: #8ab4f8;
    border: none;
    border-radius: 18px;
    padding: 0px;
}
QPushButton#sendButton:hover {
    background-color: #a9c8ff;
}
QPushButton#sendButton:pressed {
    background-color: #779fe6;
}
QPushButton#sendButton:disabled {
    background-color: #262e48;
}
QPushButton#sendButton:focus {
    border: 1px solid #e3edff;
}
QPushButton#stopButton {
    background-color: #2d2a3f;
    color: #ffd0d8;
    border: 1px solid #4b3a55;
    border-radius: 18px;
    padding: 0px 13px 0px 11px;
    font-size: 12px;
    font-weight: 700;
}
QPushButton#stopButton:hover {
    background-color: #3a314d;
    border-color: #6d4c6b;
}
QPushButton#stopButton:disabled {
    color: #8a7d95;
    background-color: #242235;
    border-color: #38334a;
}
QLabel#composerHint {
    color: #687396;
    font-size: 10.5px;
}
QFrame#isolationChip {
    background-color: #171c2d;
    border: 1px solid #262f49;
    border-radius: 10px;
}
QLabel#composerChipText {
    color: #8e9bbf;
    font-size: 10.5px;
    font-weight: 600;
}

/* ─── Inspector ─────────────────────────────────────────────── */
QFrame#agentInspector {
    background-color: #151828;
    border: none;
    border-left: 1px solid #222840;
}
QLabel#inspectorTitle {
    color: #e9eeff;
    font-size: 13px;
    font-weight: 700;
}
QPushButton#inspectorTab {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    color: #7c87aa;
    font-size: 12px;
    font-weight: 600;
    padding: 8px 10px;
}
QPushButton#inspectorTab:hover {
    color: #bcc8e9;
}
QPushButton#inspectorTab:checked {
    color: #e7eeff;
    border-bottom: 2px solid #8ab4f8;
}
QScrollArea#inspectorScroll {
    background: transparent;
    border: none;
}
QWidget#inspectorScrollContent {
    background: transparent;
}
QFrame#inspectorCard {
    background-color: #1a1e31;
    border: 1px solid #28304a;
    border-radius: 12px;
}
QLabel#cardEyebrow {
    color: #7380a5;
    font-size: 9.5px;
    font-weight: 700;
}
QLabel#cardTitle {
    color: #edf2ff;
    font-size: 13px;
    font-weight: 600;
}
QLabel#cardBody {
    color: #8c98bc;
    font-size: 11.5px;
}
QLabel#cardValue {
    color: #dce4ff;
    font-size: 11.5px;
    font-weight: 500;
}
QLabel#cardKey {
    color: #7c87aa;
    font-size: 11px;
}
QLabel#cardPath {
    color: #a9bcdf;
    font-size: 11px;
}
QLabel#statusTextOk {
    color: #8fe0cd;
    font-size: 11px;
    font-weight: 600;
}
QLabel#statusTextIdle {
    color: #f5c27a;
    font-size: 11px;
    font-weight: 600;
}
QLabel#inspectorEmptyTitle {
    color: #9aa6c9;
    font-size: 12px;
    font-weight: 600;
}
QLabel#inspectorEmptyBody {
    color: #6c7799;
    font-size: 11px;
}
QFrame#activityCard {
    background-color: #1a1e31;
    border: 1px solid #28304a;
    border-radius: 10px;
}
QLabel#activityTitle {
    color: #e2e9ff;
    font-size: 12px;
    font-weight: 600;
}
QLabel#activityMeta {
    color: #7d88ab;
    font-size: 10.5px;
}
QLabel#activityBody {
    color: #b6c1e0;
    font-size: 11px;
}
QLabel#activityError {
    color: #f3a7b7;
    font-size: 11px;
}
QFrame#isolationNote {
    background-color: #171c2e;
    border: 1px solid #252e48;
    border-radius: 10px;
}
QLabel#isolationNoteText {
    color: #8c98bc;
    font-size: 10.5px;
}

/* ─── Menus ─────────────────────────────────────────────────── */
QMenu#agentMenu {
    background-color: #1a1f33;
    border: 1px solid #33416a;
    border-radius: 9px;
    padding: 5px;
}
QMenu#agentMenu::item {
    background-color: transparent;
    color: #dbe4ff;
    padding: 7px 22px 7px 8px;
    border-radius: 6px;
    font-size: 12px;
}
QMenu#agentMenu::item:selected {
    background-color: #283456;
    color: #ffffff;
}
QMenu#agentMenu::item:disabled {
    color: #5e688a;
}
QMenu#agentMenu::separator {
    height: 1px;
    background-color: #2c3550;
    margin: 4px 6px;
}
QMenu#agentMenu::icon {
    padding-left: 8px;
}
"""


def repolish(widget: QWidget) -> None:
    """Re-evaluate style sheet rules after a dynamic property changed."""
    style = widget.style()
    if style is None:
        return
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
