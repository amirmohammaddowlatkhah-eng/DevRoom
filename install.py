"""
DevRoom — One-shot dependency installer.
Run:  python install.py
Installs every package needed by DevRoom, with progress and error handling.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Iterable


PACKAGES: list[str] = [
    # UI
    "PySide6>=6.6.0",
    "QScintilla>=2.14.1",
    "pygments>=2.17.0",
    # AI & Model
    "requests>=2.31.0",
    "numpy>=1.26.0",
    # Terminal & Execution
    "debugpy>=1.8.0",
    # Agent Tools
    "duckduckgo-search>=4.1.0",
    "beautifulsoup4>=4.12.0",
    # Python code analysis
    "jedi>=0.19.0",
    "rope>=1.11.0",
    # Data & validation
    "pydantic>=2.5.0",
    # Hardware detection
    "psutil>=5.9.0",
    "GPUtil>=1.4.0",
    # Testing
    "pytest>=7.4.0",
    # Packaging
    "pyinstaller>=6.3.0",
]

# pywinpty is Windows-only
WINDOWS_ONLY: list[str] = ["pywinpty>=2.0.10"]


def _pip_install(packages: Iterable[str]) -> bool:
    """Install a list of packages via pip. Returns True on success."""
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *packages]
    print(f"\n▶ Running: {' '.join(cmd)}\n")
    try:
        result = subprocess.run(cmd)
        return result.returncode == 0
    except Exception as exc:  # noqa: BLE001
        print(f"❌ Failed to run pip: {exc}")
        return False


def main() -> int:
    print("=" * 60)
    print("  DevRoom — Dependency Installer")
    print("=" * 60)

    all_packages = list(PACKAGES)
    if sys.platform == "win32":
        all_packages.extend(WINDOWS_ONLY)

    print(f"\nInstalling {len(all_packages)} packages...\n")
    ok = _pip_install(all_packages)

    if not ok:
        print("\n⚠️  Some packages failed to install.")
        print("   Try running each package manually to see the error.")
        return 1

    print("\n" + "=" * 60)
    print("  ✅ All dependencies installed successfully!")
    print("=" * 60)
    print("\nNext steps:")
    print("  1. Place llama-server binaries in resources/")
    print("  2. Put your .gguf model in %APPDATA%/DevRoom/models/")
    print("  3. Run: python main.py")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())