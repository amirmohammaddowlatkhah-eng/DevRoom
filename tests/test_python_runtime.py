from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app import python_runtime


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


def test_non_frozen_uses_current_interpreter(monkeypatch):
    monkeypatch.delenv("DEVROOM_PYTHON", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert python_runtime.get_python_executable() == sys.executable


def test_frozen_ignores_devroom_exe_and_uses_real_python(monkeypatch, tmp_path):
    exe = _touch(tmp_path / "app" / "python.exe")
    real = _touch(tmp_path / "python" / "python.exe")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setenv("DEVROOM_PYTHON", "")
    monkeypatch.setenv("PATH", str(exe.parent))
    monkeypatch.setattr(
        python_runtime,
        "_path_candidates",
        lambda: [str(real)],
    )
    monkeypatch.setattr(python_runtime, "_common_install_candidates", lambda: [])
    assert python_runtime.get_python_executable() == str(real)


def test_frozen_never_returns_devroom_executable(monkeypatch, tmp_path):
    exe = _touch(tmp_path / "DevRoom" / "python.exe")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delenv("DEVROOM_PYTHON", raising=False)
    monkeypatch.setenv("PATH", str(exe.parent))
    monkeypatch.setattr(python_runtime, "_common_install_candidates", lambda: [])
    monkeypatch.setattr(python_runtime, "_query_py_launcher", lambda: None)
    monkeypatch.setattr(python_runtime.shutil, "which", lambda _name: None)
    assert python_runtime.get_python_executable() != str(exe)


def test_path_candidates_skips_windowsapps_stub(monkeypatch, tmp_path):
    stub = _touch(tmp_path / "WindowsApps" / "python.exe")
    real = _touch(tmp_path / "Python313" / "python.exe")
    monkeypatch.setenv("PATH", f"{stub.parent}{python_runtime.os.pathsep}{real.parent}")
    assert python_runtime._path_candidates() == [str(real)]


def test_env_override(monkeypatch, tmp_path):
    custom = _touch(tmp_path / "custom" / "python.exe")
    monkeypatch.setenv("DEVROOM_PYTHON", str(custom))
    assert python_runtime.get_python_executable() == str(custom)
