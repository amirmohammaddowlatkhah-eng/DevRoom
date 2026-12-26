"""
DevRoom — All-in-One Project Preparation & PyInstaller EXE Builder.
Run from the repository root:
    python build_devroom_exe.py

The version comes from app/version.py (single source of truth).  Override it
for one build with the DEVROOM_VERSION / DEVROOM_BUILD environment variables:

    set DEVROOM_VERSION=0.0.3
    set DEVROOM_BUILD=3
    python build_devroom_exe.py

Outputs (all inside output/, which is git-ignored):
    output/DevRoom/DevRoom.exe             portable build
    output/DevRoom-Setup-<version>.exe     Inno Setup installer (per-user, silent-updatable)
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
MAIN_SCRIPT = PROJECT_ROOT / "main.py"
CONSTANTS_FILE = PROJECT_ROOT / "app" / "constants.py"
DIST_ROOT = PROJECT_ROOT / "output"
BUILD_ROOT = PROJECT_ROOT / "build"
APP_DIST_DIR = DIST_ROOT / "DevRoom"
EXE_OUTPUT = APP_DIST_DIR / "DevRoom.exe"
ICON_PNG = PROJECT_ROOT / "assets" / "icons" / "logo.png"
ICON_ICO = PROJECT_ROOT / "assets" / "icons" / "logo.ico"
VERSION_FILE = BUILD_ROOT / "devroom_version_info.txt"
INSTALLER_SCRIPT = PROJECT_ROOT / "installer" / "DevRoom.iss"

# Safe placeholders only — replaced by _load_version_constants() from app/version.py.
APP_VERSION = "0.0.0"
APP_VERSION_NUMERIC = (0, 0, 0, 0)
APP_NAME = "DevRoom"
APP_TITLE = "DevRoom — AI-Native Python IDE"
INSTALLER_SETUP_NAME = "DevRoom-Setup-0.0.0.exe"
COPYRIGHT = "Copyright (c) DevRoom Contributors - GPL-3.0-or-later"
TAGLINE = "MADE IN IRAN! · Created by SoloDev"

# Local packages whose every submodule is bundled (the whole program).
LOCAL_PACKAGES = (
    "agent", "agent_platform", "ai", "app", "core", "errors",
    "integrations", "memory", "team", "ui",
)


def log_step(msg: str) -> None:
    print(f"\n[DevRoom Builder] {msg}")


def ensure_pyinstaller() -> bool:
    """Ensure PyInstaller is available in the current Python environment."""
    log_step("Checking PyInstaller...")
    try:
        import PyInstaller  # noqa: F401
        print("  ✔ PyInstaller is installed.")
        return True
    except ImportError:
        print("  ⚠ PyInstaller not found. Installing via pip...")
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "pyinstaller>=6.3.0"]
        res = subprocess.run(cmd)
        if res.returncode == 0:
            print("  ✔ PyInstaller installed successfully.")
            return True
        print("  ❌ Failed to install PyInstaller.")
        return False


def ensure_frozen_safe_constants() -> None:
    """
    Ensure app/constants.py resolves PROJECT_ROOT properly when frozen
    by PyInstaller (--onedir), while keeping normal Python execution intact.
    """
    log_step("Checking app/constants.py frozen-path compatibility...")
    if not CONSTANTS_FILE.exists():
        print("  ⚠ app/constants.py not found; skipping patch.")
        return

    original = CONSTANTS_FILE.read_text(encoding="utf-8")
    if "_resolve_project_root" in original:
        print("  ✔ app/constants.py already supports frozen builds.")
        return

    target_line = "PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent"
    if target_line not in original:
        print("  ⚠ Could not find default PROJECT_ROOT line; skipping patch.")
        return

    helper_block = (
        "def _resolve_project_root() -> Path:\n"
        "    if getattr(sys, 'frozen', False):\n"
        "        return Path(sys.executable).resolve().parent\n"
        "    return Path(__file__).resolve().parent.parent\n\n\n"
        "PROJECT_ROOT: Path = _resolve_project_root()"
    )

    updated = original.replace(target_line, helper_block, 1)

    # Ensure `import sys` exists in app/constants.py
    if not re.search(r"^\s*import\s+sys\b", updated, flags=re.MULTILINE):
        if "import os" in updated:
            updated = updated.replace("import os", "import os\nimport sys", 1)
        else:
            updated = "import sys\n" + updated

    CONSTANTS_FILE.write_text(updated, encoding="utf-8")
    print("  ✔ Updated app/constants.py so frozen .exe locates assets/ and resources/.")


def ensure_windows_icon() -> None:
    """Create logo.ico from logo.png if logo.ico does not already exist."""
    log_step("Checking Windows application icon (.ico)...")
    if ICON_ICO.exists() and ICON_ICO.stat().st_size > 0:
        print(f"  ✔ Icon ready: {ICON_ICO}")
        return

    if not ICON_PNG.exists():
        print("  ⚠ No logo.png or logo.ico found; building without custom icon.")
        return

    ICON_ICO.parent.mkdir(parents=True, exist_ok=True)

    # Try Pillow first
    try:
        from PIL import Image
        img = Image.open(ICON_PNG).convert("RGBA")
        img.save(
            ICON_ICO,
            format="ICO",
            sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        print(f"  ✔ Generated {ICON_ICO} from logo.png using Pillow.")
        return
    except Exception:  # noqa: BLE001
        pass

    # Fallback to PySide6 QPixmap / QImage if available
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication, QPixmap

        _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        pm = QPixmap(str(ICON_PNG))
        if not pm.isNull():
            scaled = pm.scaled(
                256, 256,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            if scaled.save(str(ICON_ICO), "ICO"):
                print(f"  ✔ Generated {ICON_ICO} from logo.png using PySide6.")
                return
    except Exception:  # noqa: BLE001
        pass

    print("  ⚠ Could not convert logo.png to .ico automatically; continuing.")


def clean_previous_build() -> None:
    """Remove old output/build artifacts (leave the legacy dist/ folder untouched)."""
    log_step("Cleaning previous output and build folders...")
    for folder in (APP_DIST_DIR, BUILD_ROOT):
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
    for old_setup in DIST_ROOT.glob("DevRoom-Setup-*.exe"):
        try:
            old_setup.unlink()
        except OSError:
            pass
    print("  ✔ Previous output/build cleaned.")


def _load_version_constants() -> None:
    """Read version values from app/version.py so metadata stays in sync with the UI."""
    global APP_VERSION, APP_VERSION_NUMERIC, APP_NAME, APP_TITLE
    global INSTALLER_SETUP_NAME, COPYRIGHT, TAGLINE
    try:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from app import constants as _c
        from app import version as _v

        APP_VERSION = str(getattr(_v, "APP_VERSION", APP_VERSION))
        numeric = getattr(_v, "APP_VERSION_NUMERIC", APP_VERSION_NUMERIC)
        APP_VERSION_NUMERIC = tuple(int(x) for x in numeric)[:4]
        APP_NAME = str(getattr(_v, "APP_NAME", APP_NAME))
        APP_TITLE = str(getattr(_c, "APP_TITLE", APP_TITLE))
        COPYRIGHT = str(getattr(_v, "COPYRIGHT", COPYRIGHT))
        TAGLINE = str(getattr(_v, "TAGLINE", TAGLINE))
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠ Could not import app.version ({exc}); using defaults.")

    # Optional one-off overrides (used by tests / local pre-releases).
    override = os.environ.get("DEVROOM_VERSION", "").strip().lstrip("vV")
    if override:
        APP_VERSION = override
        parts = [int(p) for p in re.findall(r"\d+", override)[:4]]
        while len(parts) < 4:
            parts.append(0)
        APP_VERSION_NUMERIC = tuple(parts[:4])
    INSTALLER_SETUP_NAME = f"DevRoom-Setup-{APP_VERSION}.exe"


def write_version_file() -> Path:
    """Generate the PyInstaller Windows version-resource file (exe metadata)."""
    log_step("Generating Windows executable version metadata...")
    _load_version_constants()
    nums = tuple(APP_VERSION_NUMERIC) + (0,) * (4 - len(APP_VERSION_NUMERIC))
    filevers = ", ".join(str(n) for n in nums[:4])
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({filevers}),
    prodvers=({filevers}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', '{APP_NAME}'),
            StringStruct('FileDescription', '{APP_TITLE}'),
            StringStruct('FileVersion', '{APP_VERSION}'),
            StringStruct('InternalName', '{APP_NAME}'),
            StringStruct('LegalCopyright', '{COPYRIGHT}'),
            StringStruct('OriginalFilename', '{APP_NAME}.exe'),
            StringStruct('ProductName', '{APP_NAME}'),
            StringStruct('ProductVersion', '{APP_VERSION}'),
            StringStruct('Comments', '{TAGLINE}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    VERSION_FILE.write_text(content, encoding="utf-8")
    print(f"  ✔ Version metadata written: {APP_NAME} {APP_VERSION} ({filevers})")
    return VERSION_FILE


def _local_hidden_imports() -> list[str]:
    """Collect every module inside the project's local packages."""
    found: list[str] = []
    for pkg in LOCAL_PACKAGES:
        pkg_dir = PROJECT_ROOT / pkg
        if not pkg_dir.is_dir():
            continue
        for py_file in pkg_dir.rglob("*.py"):
            if "__pycache__" in py_file.parts:
                continue
            rel = py_file.relative_to(PROJECT_ROOT).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            # Skip stray copies whose filename is not a valid Python module name.
            if not all(part.isidentifier() for part in parts):
                continue
            found.append(".".join(parts))
    return sorted(set(found))


def run_pyinstaller() -> int:
    """Execute PyInstaller with clean settings for DevRoom."""
    log_step("Running PyInstaller to build DevRoom.exe...")

    hidden_imports = [
        "agent.context",
        "agent.loop",
        "agent.memory",
        "agent.prompt_builder",
        "agent.tools.file_tools",
        "agent.tools.shell_tools",
        "agent.tools.search_tools",
        "agent.tools.code_tools",
        "agent.tools.registry",
        "ai.client",
        "ai.gguf",
        "ai.hardware",
        "ai.model_library",
        "ai.optimizer",
        "ai.server_manager",
        "app.bootstrap",
        "app.config",
        "app.constants",
        "core.events",
        "core.file_ops",
        "core.project",
        "core.project_management",
        "core.workspace",
        "errors.handler",
        "errors.logger",
        "errors.messages",
        "integrations.explorer",
        "memory.json_store",
        "memory.schema",
        "memory.store",
        "ui.main_window",
        "ui.project_management",
        "ui.project_management.board",
        "ui.project_management.dialogs",
        "ui.project_management.style",
        "ui.project_management.window",
        "ui.theme_manager",
        "ui.widgets.ai_panel",
        "ui.widgets.editor",
        "ui.widgets.file_tree",
        "ui.widgets.inline_assist",
        "ui.widgets.model_load_settings",
        "ui.widgets.model_manager",
        "ui.widgets.settings_dialog",
        "ui.widgets.tab_manager",
        "ui.widgets.terminal",
        "pygments.lexers.python",
        "jedi",
        "parso",
        "psutil",
        "pydantic",
        "duckduckgo_search",
        "bs4",
        "lxml",
        "primp",
        "pycrdt",
        "GPUtil",
    ]
    # Bundle every module of every local package (team, agent_platform, ui.agent, ...).
    for mod in _local_hidden_imports():
        if mod not in hidden_imports:
            hidden_imports.append(mod)

    cmd: list[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name", "DevRoom",
        "--distpath", str(DIST_ROOT),
        "--workpath", str(BUILD_ROOT),
        "--paths", str(PROJECT_ROOT),
        "--collect-all", "jedi",
        "--collect-all", "parso",
        "--collect-all", "pygments",
        "--collect-all", "duckduckgo_search",
    ]

    for mod in hidden_imports:
        cmd.extend(["--hidden-import", mod])

    if ICON_ICO.exists() and ICON_ICO.stat().st_size > 0:
        cmd.extend(["--icon", str(ICON_ICO)])

    if VERSION_FILE.exists():
        cmd.extend(["--version-file", str(VERSION_FILE)])

    cmd.append(str(MAIN_SCRIPT))

    print("  ▶ Command:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    return proc.returncode


def bundle_runtime_folders() -> None:
    """Copy required runtime directories (assets, resources) next to DevRoom.exe."""
    log_step("Bundling assets and resources next to DevRoom.exe...")
    APP_DIST_DIR.mkdir(parents=True, exist_ok=True)

    for folder_name in ("assets", "resources"):
        src = PROJECT_ROOT / folder_name
        dst = APP_DIST_DIR / folder_name
        if src.exists() and src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
            print(f"  ✔ Copied {folder_name}/ → {dst}")
        else:
            print(f"  ⚠ Optional folder not found: {src}")

    # Bundle the changelog + license next to the app so the updater can fall
    # back to CHANGELOG.md for "What's new" and the license travels with exe.
    assets_dst = APP_DIST_DIR / "assets"
    assets_dst.mkdir(parents=True, exist_ok=True)
    for name, target_dir in (
        ("CHANGELOG.md", assets_dst),
        ("LICENSE", APP_DIST_DIR),
        ("NOTICE", APP_DIST_DIR),
    ):
        src = PROJECT_ROOT / name
        if src.is_file():
            shutil.copy2(src, target_dir / name)
            print(f"  ✔ Bundled {name}")
        else:
            print(f"  ⚠ Optional file not found: {src}")


def find_iscc() -> Path | None:
    """Locate the Inno Setup command-line compiler (ISCC.exe)."""
    candidates: list[Path] = []
    env_path = os.environ.get("ISCC_PATH", "").strip()
    if env_path:
        candidates.append(Path(env_path))
    which = shutil.which("ISCC.exe") or shutil.which("iscc")
    if which:
        candidates.append(Path(which))
    local = os.environ.get("LOCALAPPDATA", "")
    roots: list[Path] = []
    if local:
        roots.append(Path(local) / "Programs")
    for base in (r"C:\Program Files (x86)", r"C:\Program Files"):
        roots.append(Path(base))
    for root in roots:
        for ver in ("Inno Setup 7", "Inno Setup 6"):
            candidates.append(root / ver / "ISCC.exe")
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    # Last resort: shallow search in the common install roots.
    for root in roots:
        if not root.exists():
            continue
        try:
            for hit in root.glob("*Inno Setup*/ISCC.exe"):
                return hit
        except OSError:
            continue
    return None


def build_installer() -> Path | None:
    """Compile the Inno Setup script into output/DevRoom-Setup-0.0.1-beta.exe."""
    log_step("Building Windows installer (Inno Setup)...")
    setup_path = DIST_ROOT / INSTALLER_SETUP_NAME
    if not INSTALLER_SCRIPT.exists():
        print(f"  ⚠ Installer script not found: {INSTALLER_SCRIPT}")
        return None
    iscc = find_iscc()
    if iscc is None:
        print("  ⚠ Inno Setup (ISCC.exe) was not found; skipping installer compilation.")
        print("    Install Inno Setup 6/7 or set ISCC_PATH, then run:")
        print(f'      ISCC.exe "{INSTALLER_SCRIPT}"')
        return None
    print(f"  ▶ Compiler: {iscc}")
    nums = tuple(APP_VERSION_NUMERIC) + (0,) * (4 - len(APP_VERSION_NUMERIC))
    ver_numeric = ".".join(str(n) for n in nums[:4])
    proc = subprocess.run(
        [
            str(iscc),
            f"/DMyAppVersion={APP_VERSION}",
            f"/DMyAppVersionNumeric={ver_numeric}",
            str(INSTALLER_SCRIPT),
        ],
        cwd=str(INSTALLER_SCRIPT.parent),
    )
    if proc.returncode != 0 or not setup_path.exists():
        print(f"  ❌ Inno Setup failed (exit code {proc.returncode}).")
        return None
    print(f"  ✔ Installer created: {setup_path}")
    return setup_path


def _ensure_utf8_console() -> None:
    """Avoid UnicodeEncodeError when output is redirected to a cp1252 pipe."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    _ensure_utf8_console()
    _load_version_constants()
    print("=" * 68)
    print(f"  DevRoom {APP_VERSION} — Automated EXE Preparation & PyInstaller Builder")
    print(f"  {TAGLINE}")
    print("=" * 68)

    if not MAIN_SCRIPT.exists():
        print(f"\n❌ main.py not found in {PROJECT_ROOT}")
        return 1

    if not ensure_pyinstaller():
        return 1

    ensure_frozen_safe_constants()
    ensure_windows_icon()
    clean_previous_build()
    write_version_file()

    rc = run_pyinstaller()
    if rc != 0:
        print(f"\n❌ PyInstaller exited with code {rc}.")
        return rc

    bundle_runtime_folders()

    if not EXE_OUTPUT.exists():
        print(f"\n❌ Expected executable not found at {EXE_OUTPUT}")
        return 1

    setup_path = build_installer()

    print("\n" + "=" * 68)
    print(f"  ✅ SUCCESS! DevRoom {APP_VERSION} is ready:")
    print(f"  Folder app : {EXE_OUTPUT}")
    if setup_path is not None:
        print(f"  Installer  : {setup_path}")
    else:
        print("  Installer  : NOT BUILT (install Inno Setup and re-run)")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"\n❌ Unexpected error: {exc}", file=sys.stderr)
        sys.exit(1)
