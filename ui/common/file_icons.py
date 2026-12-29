"""Per-file-type icon lookup for the project tree and editor tabs.

The icon assets themselves live in ``assets/icons/file-*.svg`` and are generated
by ``scripts/generate_file_icons.py``.  This module only decides *which* icon a
path gets:

1. exact file name (``Dockerfile``, ``LICENSE``, ``.gitignore`` ...),
2. file-name prefix (``Dockerfile.dev``, ``requirements-dev.txt`` ...),
3. file extension (``.py`` -> ``file-py``, ``.png`` -> ``file-img`` ...),
4. otherwise a neutral, theme-aware file icon.

Brand icons use fixed colours so a Python file is always blue and a JavaScript
file always yellow, in both the dark and the light theme.  Neutral icons use the
active theme palette and therefore refresh automatically when the theme changes.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from PySide6.QtGui import QIcon

from ui.common.icons import make_icon

PathLike = Union[str, Path]

# ── extension -> icon asset ─────────────────────────────────────────────────
_EXT_ICONS: dict[str, str] = {
    # Python
    ".py": "file-py", ".pyw": "file-py", ".pyi": "file-py",
    ".pyx": "file-py", ".pxd": "file-py",
    ".ipynb": "file-ipynb",
    # JavaScript / TypeScript / web frameworks
    ".js": "file-js", ".mjs": "file-js", ".cjs": "file-js",
    ".jsx": "file-jsx",
    ".ts": "file-ts", ".mts": "file-ts", ".cts": "file-ts",
    ".tsx": "file-tsx",
    ".vue": "file-vue", ".svelte": "file-svelte",
    ".html": "file-html", ".htm": "file-html", ".xhtml": "file-html",
    ".hbs": "file-html", ".ejs": "file-html",
    ".css": "file-css", ".styl": "file-css",
    ".scss": "file-scss", ".sass": "file-sass", ".less": "file-less",
    # Data, markup & configuration
    ".json": "file-json", ".jsonc": "file-json", ".json5": "file-json",
    ".webmanifest": "file-json",
    ".yaml": "file-yaml", ".yml": "file-yaml",
    ".toml": "file-toml",
    ".ini": "file-ini", ".cfg": "file-ini", ".conf": "file-ini",
    ".properties": "file-ini",
    ".xml": "file-xml", ".xsd": "file-xml", ".xsl": "file-xml",
    ".xslt": "file-xml", ".plist": "file-xml", ".resx": "file-xml",
    ".csv": "file-csv", ".tsv": "file-csv",
    ".md": "file-md", ".markdown": "file-md", ".mdx": "file-md",
    ".rst": "file-rst",
    ".txt": "file-txt", ".text": "file-txt", ".log": "file-txt",
    ".sql": "file-sql",
    ".db": "file-db", ".sqlite": "file-db", ".sqlite3": "file-db",
    ".mdb": "file-db", ".accdb": "file-db",
    # Shells
    ".sh": "file-sh", ".bash": "file-sh", ".zsh": "file-sh",
    ".fish": "file-sh", ".ksh": "file-sh",
    ".ps1": "file-ps1", ".psm1": "file-ps1", ".psd1": "file-ps1",
    ".bat": "file-bat", ".cmd": "file-bat",
    # Compiled / systems languages
    ".c": "file-c", ".h": "file-c",
    ".cpp": "file-cpp", ".cxx": "file-cpp", ".cc": "file-cpp",
    ".hpp": "file-cpp", ".hxx": "file-cpp", ".hh": "file-cpp", ".ino": "file-cpp",
    ".cs": "file-cs", ".csx": "file-cs",
    ".java": "file-java",
    ".kt": "file-kt", ".kts": "file-kt",
    ".go": "file-go",
    ".rs": "file-rs",
    ".rb": "file-rb", ".erb": "file-rb",
    ".php": "file-php", ".phtml": "file-php",
    ".swift": "file-swift",
    ".m": "file-objc", ".mm": "file-objc",
    ".scala": "file-scala", ".sc": "file-scala",
    ".lua": "file-lua",
    ".r": "file-r", ".rmd": "file-r",
    ".dart": "file-dart",
    ".pl": "file-perl", ".pm": "file-perl",
    ".ex": "file-elixir", ".exs": "file-elixir",
    ".erl": "file-erlang", ".hrl": "file-erlang",
    ".hs": "file-haskell", ".lhs": "file-haskell",
    ".clj": "file-clojure", ".cljs": "file-clojure",
    ".cljc": "file-clojure", ".edn": "file-clojure",
    ".jl": "file-julia",
    ".nim": "file-nim",
    ".zig": "file-zig",
    ".v": "file-verilog", ".sv": "file-verilog", ".svh": "file-verilog",
    ".vhd": "file-verilog", ".vhdl": "file-verilog",
    ".asm": "file-asm", ".s": "file-asm",
    ".f": "file-fortran", ".f90": "file-fortran", ".f95": "file-fortran",
    ".for": "file-fortran",
    ".groovy": "file-groovy", ".gradle": "file-groovy",
    ".mat": "file-matlab",
    ".sol": "file-solidity",
    ".graphql": "file-graphql", ".gql": "file-graphql",
    ".proto": "file-proto",
    ".tf": "file-tf", ".tfvars": "file-tf", ".hcl": "file-tf",
    # Documents, spreadsheets & presentations
    ".pdf": "file-pdf",
    ".doc": "file-doc", ".docx": "file-doc", ".odt": "file-doc",
    ".rtf": "file-doc", ".pages": "file-doc",
    ".xls": "file-xls", ".xlsx": "file-xls", ".ods": "file-xls",
    ".numbers": "file-xls",
    ".ppt": "file-ppt", ".pptx": "file-ppt", ".odp": "file-ppt",
    # Images
    ".png": "file-img", ".jpg": "file-img", ".jpeg": "file-img",
    ".gif": "file-img", ".bmp": "file-img", ".ico": "file-img",
    ".svg": "file-img", ".webp": "file-img", ".tif": "file-img",
    ".tiff": "file-img", ".avif": "file-img", ".heic": "file-img",
    ".psd": "file-img", ".ai": "file-img", ".xcf": "file-img",
    # Audio / video
    ".mp3": "file-audio", ".wav": "file-audio", ".ogg": "file-audio",
    ".flac": "file-audio", ".aac": "file-audio", ".m4a": "file-audio",
    ".wma": "file-audio", ".opus": "file-audio", ".mid": "file-audio",
    ".midi": "file-audio",
    ".mp4": "file-video", ".mkv": "file-video", ".avi": "file-video",
    ".mov": "file-video", ".webm": "file-video", ".wmv": "file-video",
    ".flv": "file-video", ".m4v": "file-video", ".mpg": "file-video",
    ".mpeg": "file-video",
    # Archives
    ".zip": "file-zip", ".tar": "file-zip", ".gz": "file-zip",
    ".tgz": "file-zip", ".bz2": "file-zip", ".xz": "file-zip",
    ".7z": "file-zip", ".rar": "file-zip", ".zst": "file-zip",
    ".jar": "file-zip", ".war": "file-zip", ".apk": "file-zip",
    ".dmg": "file-zip", ".iso": "file-zip",
    # Fonts
    ".ttf": "file-font", ".otf": "file-font", ".woff": "file-font",
    ".woff2": "file-font", ".eot": "file-font",
    # Binaries & certificates
    ".exe": "file-binary", ".dll": "file-binary", ".so": "file-binary",
    ".dylib": "file-binary", ".bin": "file-binary", ".o": "file-binary",
    ".lib": "file-binary", ".a": "file-binary", ".class": "file-binary",
    ".pyc": "file-binary", ".wasm": "file-binary",
    ".pem": "file-key", ".crt": "file-key", ".cer": "file-key",
    ".key": "file-key", ".pfx": "file-key", ".p12": "file-key",
    ".pub": "file-key", ".gpg": "file-key", ".asc": "file-key",
    # 3D assets
    ".obj": "file-3d", ".stl": "file-3d", ".fbx": "file-3d",
    ".blend": "file-3d", ".dae": "file-3d", ".3ds": "file-3d",
    ".gltf": "file-3d", ".glb": "file-3d",
}

# ── exact file names -> icon asset ──────────────────────────────────────────
_SPECIAL_NAMES: dict[str, str] = {
    "dockerfile": "file-docker",
    "containerfile": "file-docker",
    ".dockerignore": "file-docker",
    "makefile": "file-make",
    "gnumakefile": "file-make",
    "cmakelists.txt": "file-cmake",
    "license": "file-license",
    "license.txt": "file-license",
    "license.md": "file-license",
    "copying": "file-license",
    "notice": "file-license",
    "requirements.txt": "file-pip",
    "pipfile": "file-pip",
    "pipfile.lock": "file-pip",
    "pyproject.toml": "file-py",
    "setup.py": "file-py",
    "setup.cfg": "file-py",
    "package.json": "file-npm",
    "package-lock.json": "file-npm",
    "yarn.lock": "file-npm",
    "pnpm-lock.yaml": "file-npm",
    ".npmrc": "file-npm",
    ".yarnrc": "file-npm",
    "tsconfig.json": "file-ts",
    "jsconfig.json": "file-js",
    ".gitignore": "file-git",
    ".gitattributes": "file-git",
    ".gitmodules": "file-git",
    ".gitconfig": "file-git",
    ".gitkeep": "file-git",
    ".editorconfig": "file-config",
    ".prettierrc": "file-config",
    ".prettierignore": "file-config",
    ".eslintrc": "file-config",
    ".eslintrc.json": "file-config",
    ".babelrc": "file-config",
    "cargo.toml": "file-rs",
    "cargo.lock": "file-rs",
    "go.mod": "file-go",
    "go.sum": "file-go",
    "gemfile": "file-rb",
    "gemfile.lock": "file-rb",
    "composer.json": "file-php",
    "composer.lock": "file-php",
    "pubspec.yaml": "file-dart",
    "pubspec.lock": "file-dart",
    "package.swift": "file-swift",
    "build.gradle": "file-groovy",
    "settings.gradle": "file-groovy",
    "pom.xml": "file-java",
    "build.sbt": "file-scala",
    "mix.exs": "file-elixir",
    "jenkinsfile": "file-groovy",
    "vagrantfile": "file-config",
    "procfile": "file-config",
    ".htaccess": "file-config",
    "nginx.conf": "file-config",
    ".python-version": "file-py",
    ".ds_store": "file-binary",
    "thumbs.db": "file-binary",
}

# ── file-name prefixes -> icon asset ────────────────────────────────────────
_SPECIAL_PREFIXES: tuple[tuple[str, str], ...] = (
    ("dockerfile.", "file-docker"),
    ("containerfile.", "file-docker"),
    ("requirements-", "file-pip"),
    ("requirements_", "file-pip"),
    (".env", "file-env"),
)

GENERIC_ICON = "file-generic"
FOLDER_ICON = "folder-closed"
FOLDER_OPEN_ICON = "folder-expanded"


def icon_name_for_path(path: PathLike, *, is_dir: bool = False,
                       expanded: bool = False) -> str:
    """Return the icon asset name for ``path``."""
    p = Path(path)
    if is_dir:
        return FOLDER_OPEN_ICON if expanded else FOLDER_ICON

    name = p.name.lower()
    if not name:
        return GENERIC_ICON
    if name in _SPECIAL_NAMES:
        return _SPECIAL_NAMES[name]
    for prefix, icon in _SPECIAL_PREFIXES:
        if name.startswith(prefix):
            return icon
    return _EXT_ICONS.get(p.suffix.lower(), GENERIC_ICON)


_cache: dict[tuple[str, int, str, str], QIcon] = {}


def _theme_key() -> tuple[str, str]:
    try:
        from ui.theme_manager import active_colors, active_theme

        return active_theme(), str(active_colors().get("accent", ""))
    except Exception:  # noqa: BLE001
        return "dark", ""


def file_icon(path: PathLike, size: int = 16, *, is_dir: bool = False,
              expanded: bool = False) -> QIcon:
    """Return a cached, HiDPI-aware icon for a file or folder path."""
    name = icon_name_for_path(path, is_dir=is_dir, expanded=expanded)
    key = (name, int(size), _theme_key())
    icon = _cache.get(key)
    if icon is None:
        # The file tree asks for the same handful of icons on every repaint;
        # caching the QIcon keeps scrolling smooth.
        if len(_cache) > 256:
            _cache.clear()
        icon = make_icon(name, None, int(size))
        _cache[key] = icon
    return icon


def clear_cache() -> None:
    _cache.clear()
