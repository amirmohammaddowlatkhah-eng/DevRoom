"""
Model library management for DevRoom.

- Configurable single library folder (defaults to %APPDATA%/DevRoom/models)
- Recursive scan for .gguf models
- Create/remove shortcuts (.lnk on Windows, .link.json fallback) so models that
  live anywhere on any drive can be used from the central library folder
- Resolves Windows shortcuts via the model registry or WScript.Shell
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ai.gguf import GgufInfo, guess_quantization, inspect_gguf
from ai.optimizer import estimate_model_params_b
from app.constants import MODEL_FILE_EXTENSION, MODELS_DIR, REGISTRY_FILE, USER_DATA_ROOT

logger = logging.getLogger(__name__)


@dataclass
class ModelRecord:
    path: Path            # real .gguf file (target)
    library_path: Path    # file/shortcut inside the library folder
    name: str
    size_bytes: int
    params_b: float
    quant: str
    architecture: str
    gguf: GgufInfo
    is_link: bool = False
    link_kind: str = ""   # "lnk" | "link" | "symlink" | ""

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024 * 1024)

    @property
    def size_gb(self) -> float:
        return self.size_bytes / (1024 ** 3)

    @property
    def display_name(self) -> str:
        return self.path.name


def resolve_models_dir(config=None) -> Path:
    """Return the configured models library folder (default: AppData/DevRoom/models)."""
    if config is None:
        try:
            from app.config import get_config
            config = get_config()
        except Exception:  # noqa: BLE001
            config = None
    raw = config.get("models_dir") if config is not None else None
    if raw:
        try:
            p = Path(os.path.expandvars(str(raw))).expanduser()
            return p
        except Exception:  # noqa: BLE001
            pass
    return MODELS_DIR


def default_models_dir() -> Path:
    """Return the default AppData library folder (%APPDATA%/DevRoom/models)."""
    return MODELS_DIR


def is_default_models_dir(path: Path | str) -> bool:
    return _norm_key(Path(path)) == _norm_key(MODELS_DIR)


_SHARD_RE = re.compile(r"-(\d{3,5})-of-(\d{3,5})\.gguf$", re.IGNORECASE)


def is_projector_file(path: Path | str) -> bool:
    """True for multimodal projector files (mmproj / projector GGUF files)."""
    low = Path(str(path)).name.lower()
    return "mmproj" in low or "projector" in low


def is_continuation_shard(path: Path | str) -> bool:
    """True for split-GGUF shards after the first (e.g. *-00002-of-00003.gguf)."""
    m = _SHARD_RE.search(Path(str(path)).name)
    if not m:
        return False
    try:
        return int(m.group(1)) > 1
    except ValueError:
        return False


def find_gguf_files_in_folder(folder: Path | str) -> list[Path]:
    """
    Recursively find usable model .gguf files inside an arbitrary folder
    (e.g. on another drive). Skips projector files and continuation shards.
    """
    root = Path(folder)
    found: list[Path] = []
    if not root.is_dir():
        return found
    skip_dirs = {".git", ".hg", ".svn", "__pycache__", "node_modules", "$recycle.bin", "system volume information"}
    for cur, dirs, files in os.walk(root):
        dirs[:] = [
            d for d in dirs
            if d.lower() not in skip_dirs and not d.startswith(".")
        ]
        cur_path = Path(cur)
        for fname in files:
            low = fname.lower()
            if not low.endswith(MODEL_FILE_EXTENSION):
                continue
            candidate = cur_path / fname
            if is_projector_file(candidate) or is_continuation_shard(candidate):
                continue
            found.append(candidate)
    found.sort(key=lambda p: str(p).lower())
    return found


def _is_within(path: Path | str, parent: Path | str) -> bool:
    """True if `path` is inside `parent` (drive-aware, safe across drives)."""
    try:
        child = os.path.normcase(os.path.abspath(str(path)))
        root = os.path.normcase(os.path.abspath(str(parent)))
        return os.path.commonpath([child, root]) == root
    except (ValueError, OSError):
        return False


def ensure_models_dir(path: Optional[Path] = None, config=None) -> Path:
    target = Path(path) if path is not None else resolve_models_dir(config)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Could not create models directory %s: %s", target, exc)
    return target


def set_models_dir(path: Optional[Path | str], config=None) -> Path:
    """
    Persist the models library folder in config and create it if missing.

    Passing None (or an empty string) resets to the default
    %APPDATA%/DevRoom/models folder.
    """
    if config is None:
        from app.config import get_config
        config = get_config()
    if path is None or not str(path).strip():
        config.set("models_dir", None)
        target = MODELS_DIR
    else:
        target = Path(str(path)).expanduser()
        try:
            target = target.resolve()
        except OSError:
            target = target.absolute()
        try:
            is_default = _norm_key(target) == _norm_key(MODELS_DIR)
        except Exception:  # noqa: BLE001
            is_default = False
        config.set("models_dir", None if is_default else str(target))
    return ensure_models_dir(target)


def find_mmproj_candidates(model_path: Path | str) -> list[Path]:
    """
    Look for multimodal projector files that belong to a model.

    Searches the model's folder (and an optional sibling 'mmproj' folder) for
    .gguf files whose name looks like a projector (mmproj / projector / vision).
    """
    model = Path(model_path)
    parent = model.parent
    if not parent.is_dir():
        return []
    found: dict[str, Path] = {}
    try:
        for p in parent.glob("*.gguf"):
            try:
                if p.resolve() == model.resolve():
                    continue
            except OSError:
                pass
            low = p.name.lower()
            if "mmproj" in low or "projector" in low or low.startswith("vision"):
                found[_norm_key(p)] = p
    except OSError:
        pass
    sub = parent / "mmproj"
    if sub.is_dir():
        try:
            for p in sub.glob("*.gguf"):
                found.setdefault(_norm_key(p), p)
        except OSError:
            pass
    return sorted(found.values(), key=lambda p: p.name.lower())


def find_draft_candidates(model_path: Path | str) -> list[Path]:
    """
    Look for speculative-decoding draft models that live next to a model.

    A draft model is a smaller GGUF in the same folder whose name contains
    "draft" (e.g. ``Qwen3-0.6B-draft-Q4_K_M.gguf`` or ``draft-...gguf``).
    Projector files, continuation shards and the model itself are skipped.
    """
    model = Path(model_path)
    parent = model.parent
    if not parent.is_dir():
        return []
    try:
        model_key = _norm_key(model.resolve())
    except OSError:
        model_key = _norm_key(model)
    found: list[Path] = []
    try:
        for p in parent.glob("*.gguf"):
            low = p.name.lower()
            if "draft" not in low:
                continue
            if is_projector_file(p) or is_continuation_shard(p):
                continue
            try:
                if _norm_key(p.resolve()) == model_key:
                    continue
            except OSError:
                pass
            found.append(p)
    except OSError:
        pass
    # Prefer the smallest/most specifically named draft file.
    found.sort(key=lambda p: (len(p.name), p.name.lower()))
    return found


# ── Registry of shortcuts ────────────────────────────────────────────────
def _norm_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _load_registry() -> dict[str, Any]:
    try:
        if REGISTRY_FILE.exists():
            data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("shortcuts", {})
                if isinstance(data["shortcuts"], dict):
                    return data
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not read model registry: %s", exc)
    return {"version": 1, "shortcuts": {}}


def _save_registry(data: dict[str, Any]) -> None:
    try:
        REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = REGISTRY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(REGISTRY_FILE)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not save model registry: %s", exc)


def _find_registry_target(registry: dict[str, Any], link_path: Path) -> Optional[Path]:
    shortcuts = registry.get("shortcuts", {})
    if not isinstance(shortcuts, dict):
        return None
    key = _norm_key(link_path)
    for k, v in shortcuts.items():
        if _norm_key(k) == key:
            try:
                return Path(str(v))
            except Exception:  # noqa: BLE001
                return None
    return None


def _register_shortcut(link_path: Path, target: Path) -> None:
    data = _load_registry()
    shortcuts = data.setdefault("shortcuts", {})
    shortcuts[str(link_path)] = str(target)
    _save_registry(data)


def _unregister_shortcut(link_path: Path) -> None:
    data = _load_registry()
    shortcuts = data.get("shortcuts")
    if not isinstance(shortcuts, dict):
        return
    key = _norm_key(link_path)
    removed = False
    for k in list(shortcuts.keys()):
        if _norm_key(k) == key:
            shortcuts.pop(k, None)
            removed = True
    if removed:
        _save_registry(data)


# ── Windows shortcut helpers ─────────────────────────────────────────────
def _resolve_windows_lnk_with_powershell(lnk_path: Path) -> Optional[Path]:
    if os.name != "nt":
        return None
    env = os.environ.copy()
    env["DEVROOM_LNK"] = str(lnk_path)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:DEVROOM_LNK); "
        "Write-Output $sc.TargetPath"
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stderr=subprocess.DEVNULL,
            timeout=10,
            text=True,
            env=env,
            creationflags=flags,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not resolve shortcut %s: %s", lnk_path, exc)
        return None
    raw = (out or "").strip().strip('"').lstrip("\ufeff")
    if not raw:
        return None
    try:
        return Path(raw)
    except Exception:  # noqa: BLE001
        return None


def _create_windows_lnk(link_path: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    env = os.environ.copy()
    env["DEVROOM_LNK_PATH"] = str(link_path)
    env["DEVROOM_LNK_TARGET"] = str(target)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:DEVROOM_LNK_PATH); "
        "$sc.TargetPath = $env:DEVROOM_LNK_TARGET; "
        "$sc.WorkingDirectory = Split-Path -Parent $env:DEVROOM_LNK_TARGET; "
        "$sc.Description = 'DevRoom model shortcut'; "
        "$sc.Save()"
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            env=env,
            creationflags=flags,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not create Windows shortcut %s: %s", link_path, exc)
        return False
    return proc.returncode == 0 and link_path.exists()


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    for i in range(2, 1000):
        candidate = path.with_name(f"{stem} ({i}){suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{stem} ({os.getpid()}){suffix}")


def create_model_shortcut(models_dir: Path | str, target: Path | str) -> tuple[Path, bool]:
    """
    Add an external model to the library.

    Returns (library_entry_path, created_link). If the model already lives in
    the library folder, returns (target_path, False) without creating a shortcut.
    """
    lib = Path(models_dir)
    lib.mkdir(parents=True, exist_ok=True)
    target_path = Path(target).expanduser()
    try:
        target_resolved = target_path.resolve()
    except OSError:
        target_resolved = target_path.absolute()

    if not target_resolved.exists() or not target_resolved.is_file():
        raise FileNotFoundError(f"Model file not found: {target_path}")
    if target_resolved.suffix.lower() != MODEL_FILE_EXTENSION:
        raise ValueError(f"Not a {MODEL_FILE_EXTENSION} model file: {target_path.name}")

    # Already inside the library (including subfolders) -> no shortcut needed.
    if _is_within(target_resolved, lib):
        return target_resolved, False

    # Reuse an existing shortcut that already points to this exact model.
    registry = _load_registry()
    shortcuts = registry.get("shortcuts", {})
    target_key = _norm_key(target_resolved)
    if isinstance(shortcuts, dict):
        for k, v in shortcuts.items():
            try:
                lp = Path(k)
                if (
                    _norm_key(v) == target_key
                    and lp.exists()
                    and _is_within(lp, lib)
                ):
                    return lp, True
            except Exception:  # noqa: BLE001
                continue

    if os.name == "nt":
        link_path = _unique_path(lib / f"{target_resolved.name}.lnk")
        if _create_windows_lnk(link_path, target_resolved):
            _register_shortcut(link_path, target_resolved)
            return link_path, True
        # Fallback if PowerShell/WScript.Shell is unavailable or blocked.
        link_path = _unique_path(lib / f"{target_resolved.name}.link.json")
        link_path.write_text(
            json.dumps({"target": str(target_resolved)}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        _register_shortcut(link_path, target_resolved)
        return link_path, True

    # Non-Windows: try symlink first, fallback to JSON pointer file.
    link_path = _unique_path(lib / target_resolved.name)
    try:
        os.symlink(target_resolved, link_path)
        _register_shortcut(link_path, target_resolved)
        return link_path, True
    except OSError:
        pass
    link_path = _unique_path(lib / f"{target_resolved.name}.link.json")
    link_path.write_text(
        json.dumps({"target": str(target_resolved)}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return link_path, True


def link_legacy_models(
    models_dir: Path | str,
    legacy_root: Path | str = USER_DATA_ROOT,
) -> list[tuple[Path, bool]]:
    """
    Discover legacy .gguf files placed directly in %APPDATA%/DevRoom (outside the
    models library) and create shortcuts for them inside the library folder.

    Only used for the default AppData layout. Returns [(library_entry, created_link)].
    """
    lib = Path(models_dir)
    root = Path(legacy_root)
    results: list[tuple[Path, bool]] = []
    try:
        if not root.exists() or _norm_key(root) == _norm_key(lib):
            return results
        for candidate in sorted(root.glob(f"*{MODEL_FILE_EXTENSION}")):
            try:
                if candidate.is_file() and not _is_within(candidate, lib):
                    results.append(create_model_shortcut(lib, candidate))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not link legacy model %s: %s", candidate, exc)
    except OSError as exc:
        logger.debug("Legacy model scan failed in %s: %s", root, exc)
    return results


def remove_model_shortcut(record: ModelRecord) -> bool:
    """Remove the shortcut/link for a linked model without touching the model file."""
    if not record.is_link:
        return False
    link = record.library_path
    try:
        if link.exists() or link.is_symlink():
            link.unlink()
        _unregister_shortcut(link)
        return True
    except OSError as exc:
        logger.warning("Could not remove shortcut %s: %s", link, exc)
        return False


def _resolve_entry(entry: Path, registry: dict[str, Any]) -> tuple[Optional[Path], str]:
    """Resolve a library entry (real file, .lnk, .link.json, symlink) to a .gguf path."""
    try:
        if entry.suffix.lower() == MODEL_FILE_EXTENSION:
            if entry.is_symlink():
                return entry.resolve(), "symlink"
            return entry, ""
        if entry.name.lower().endswith(".link.json"):
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
                raw = data.get("target") if isinstance(data, dict) else None
                if raw:
                    return Path(str(raw)), "link"
            except Exception:  # noqa: BLE001
                pass
            return _find_registry_target(registry, entry), "link"
        if entry.suffix.lower() == ".lnk":
            target = _find_registry_target(registry, entry)
            if target is None:
                target = _resolve_windows_lnk_with_powershell(entry)
                if target is not None:
                    _register_shortcut(entry, target)
            return target, "lnk"
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not resolve library entry %s: %s", entry, exc)
    return None, ""


def scan_models(models_dir: Path | str) -> list[ModelRecord]:
    """Recursively discover all models in the library folder (including shortcuts)."""
    lib = Path(models_dir)
    try:
        lib.mkdir(parents=True, exist_ok=True)
    except OSError:
        return []

    entries: list[Path] = []
    try:
        for root, _dirs, files in os.walk(lib):
            root_path = Path(root)
            for fname in files:
                entries.append(root_path / fname)
    except OSError as exc:
        logger.debug("Error scanning %s: %s", lib, exc)

    registry = _load_registry()
    best_by_target: dict[str, ModelRecord] = {}

    for entry in entries:
        low = entry.name.lower()
        is_candidate = (
            low.endswith(MODEL_FILE_EXTENSION)
            or low.endswith(".lnk")
            or low.endswith(".link.json")
        )
        if not is_candidate:
            continue
        # Skip partial downloads / split shard helpers.
        if low.endswith(".part") or low.endswith(".tmp"):
            continue
        # Projector files are not standalone models; they are attached via mmproj.
        if low.endswith(MODEL_FILE_EXTENSION) and is_projector_file(entry):
            continue
        # Only list the first shard of split GGUF models (others load automatically).
        if low.endswith(MODEL_FILE_EXTENSION) and is_continuation_shard(entry):
            continue

        resolved, link_kind = _resolve_entry(entry, registry)
        if resolved is None:
            continue
        try:
            resolved = resolved.expanduser()
            if not resolved.exists() or not resolved.is_file():
                continue
            if resolved.suffix.lower() != MODEL_FILE_EXTENSION:
                continue
            st = resolved.stat()
        except OSError:
            continue

        key = _norm_key(resolved)
        gguf = inspect_gguf(resolved)
        record = ModelRecord(
            path=resolved,
            library_path=entry,
            name=resolved.name,
            size_bytes=st.st_size,
            params_b=estimate_model_params_b(resolved),
            quant=guess_quantization(resolved, gguf),
            architecture=gguf.architecture,
            gguf=gguf,
            is_link=link_kind in ("lnk", "link") or (link_kind == "symlink"),
            link_kind=link_kind,
        )

        existing = best_by_target.get(key)
        if existing is None or (existing.is_link and not record.is_link):
            best_by_target[key] = record

    models = list(best_by_target.values())
    models.sort(key=lambda r: r.name.lower())
    return models
