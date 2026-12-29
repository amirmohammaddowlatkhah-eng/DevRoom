"""
Integrated terminal widget.
Runs Python scripts and shell commands via QProcess.
"""
from __future__ import annotations

import logging
import os
import shlex
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QProcess
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from app.config import get_config
from app.constants import EventTopic
from app.python_runtime import get_python_executable
from core.events import get_bus
from core.workspace import get_workspace

logger = logging.getLogger(__name__)
_PROMPT = "❯ "


def _auto_shell() -> str:
    return "cmd.exe" if os.name == "nt" else "/bin/sh"


class TerminalWidget(QWidget):
    """A minimal terminal that runs Python files and shell commands."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._process: Optional[QProcess] = None
        self._cwd: Path = get_workspace().root or Path.cwd()
        self._build_ui()
        get_bus().subscribe(EventTopic.PROJECT_OPENED, self._on_project_opened)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Type a command and press Enter…")
        self.input.returnPressed.connect(self._on_input_entered)
        layout.addWidget(self.input)

        self.apply_settings()
        self._print_welcome()

    def apply_settings(self) -> None:
        """Re-read terminal appearance and behaviour settings from config."""
        cfg = get_config()
        family = str(cfg.get("terminal_font_family") or "Cascadia Code").strip() or "Cascadia Code"
        try:
            size = int(cfg.get_int("terminal_font_size", 10) or 10)
        except (TypeError, ValueError):
            size = 10
        self.output.setFont(QFont(family, max(6, min(48, size))))
        try:
            scrollback = int(cfg.get_int("terminal_scrollback", 5000) or 5000)
        except (TypeError, ValueError):
            scrollback = 5000
        self.output.setMaximumBlockCount(max(100, min(200000, scrollback)))

    def _configured_shell(self) -> str:
        raw = str(get_config().get("terminal_shell", "") or "").strip()
        if raw:
            raw = raw.strip('"').strip("'").strip()
            if raw:
                return raw
        return _auto_shell()

    def _on_project_opened(self, event) -> None:
        if not get_config().get_bool("terminal_follow_workspace", True):
            return
        path = event.payload.get("path")
        if path and Path(path).is_dir():
            self._cwd = Path(path)
            self._append(f"\ncwd → {self._cwd}\n")

    def _print_welcome(self) -> None:
        self._append(f"DevRoom Terminal — cwd: {self._cwd}\n")
        self._append("Type 'help' for available commands.\n\n")

    def _append(self, text: str) -> None:
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.output.setTextCursor(cursor)
        self.output.insertPlainText(text)

    def _on_input_entered(self) -> None:
        cmd = self.input.text().strip()
        self.input.clear()
        if not cmd:
            return
        self._append(f"{_PROMPT}{cmd}\n")
        self._run_command(cmd)

    def _run_command(self, cmd: str) -> None:
        if cmd == "help":
            self._append(
                "Commands:\n"
                "  help          Show this help\n"
                "  cls / clear   Clear terminal\n"
                "  cd <path>     Change directory\n"
                "  pwd           Print working directory\n"
                "  python <file> Run a Python file\n"
                "  <anything>    Run as shell command\n\n"
            )
            return
        if cmd in ("cls", "clear"):
            self.output.clear()
            return
        if cmd == "pwd":
            self._append(f"{self._cwd}\n")
            return
        if cmd.startswith("cd "):
            target = cmd[3:].strip().strip('"').strip("'")
            new_dir = (self._cwd / target).resolve()
            if new_dir.exists() and new_dir.is_dir():
                self._cwd = new_dir
                self._append(f"cwd → {self._cwd}\n")
            else:
                self._append(f"cd: no such directory: {target}\n")
            return
        if cmd.startswith("python "):
            raw = cmd[7:].strip()
            try:
                parts = shlex.split(raw, posix=(os.name != "nt"))
            except ValueError:
                parts = raw.split()
            if parts:
                # On Windows shlex(posix=False) keeps surrounding quotes in the
                # token; strip matching quotes so quoted paths with spaces work.
                parts = [
                    p[1:-1]
                    if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'")
                    else p
                    for p in parts
                ]
                script_path = Path(parts[0])
                if not script_path.is_absolute():
                    script_path = (self._cwd / script_path).resolve()
                self.run_python(script_path, args=parts[1:])
            return
        self._run_shell(cmd)

    def _run_shell(self, cmd: str) -> None:
        self._kill_running()
        proc = QProcess(self)
        proc.setWorkingDirectory(str(self._cwd))
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._on_output(proc))
        proc.finished.connect(lambda code, _s: self._on_finished(proc, code))

        shell = self._configured_shell()
        name = Path(shell).name.lower()
        if os.name == "nt":
            if name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
                proc.start(shell, ["-NoLogo", "-Command", cmd])
            else:
                proc.start(shell, ["/c", cmd])
        else:
            proc.start(shell, ["-c", cmd])

        if not proc.waitForStarted(3000):
            self._append(f"Failed to start: {cmd}\n")
            return
        self._process = proc

    def run_python(
        self,
        file_path: Path,
        debug: bool = False,
        args: Optional[list[str]] = None,
    ) -> None:
        script = Path(file_path)
        if not script.exists():
            self._append(f"File not found: {script}\n")
            return

        extra_args = args or []
        self._append(f"{_PROMPT}python {script} {' '.join(extra_args)}\n")
        get_bus().publish(
            EventTopic.RUN_STARTED,
            {"path": str(script), "debug": debug},
            source="terminal",
        )

        python_exe = get_python_executable()
        self._kill_running()
        proc = QProcess(self)
        proc.setWorkingDirectory(str(script.parent))
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._on_output(proc))
        proc.finished.connect(
            lambda code, _s: self._on_python_finished(proc, code, script)
        )

        if debug:
            proc.start(python_exe, ["-m", "pdb", str(script), *extra_args])
        else:
            proc.start(python_exe, [str(script), *extra_args])

        if not proc.waitForStarted(3000):
            self._append("Failed to start Python process.\n")
            return
        self._process = proc

    def _on_output(self, proc: QProcess) -> None:
        data = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        if data:
            self._append(data)
            get_bus().publish(EventTopic.RUN_OUTPUT, {"text": data}, source="terminal")

    def _on_finished(self, proc: QProcess, code: int) -> None:
        self._append(f"\n[exit code {code}]\n")
        self._process = None

    def _on_python_finished(self, proc: QProcess, code: int, script: Path) -> None:
        self._append(f"\n[process finished — exit code {code}]\n")
        get_bus().publish(
            EventTopic.RUN_FINISHED,
            {"path": str(script), "exit_code": code},
            source="terminal",
        )
        self._process = None

    def _kill_running(self) -> None:
        if self._process and self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.kill()
            self._process.waitForFinished(1000)
        self._process = None

    def shutdown(self) -> None:
        self._kill_running()
