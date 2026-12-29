# DevRoom — app/updater/delta.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Delta update patches between two DevRoom directory trees.

A delta patch is a small zip containing only added/changed files plus a
``delta.json`` manifest (SHA-256 and size of every file).  Applying it to an
older tree removes deleted files and writes/replaces changed ones, verifying
every hash before anything is overwritten.  This keeps future updates small
when only a few files change; the silent updater can fall back to the full
installer whenever no delta is published for the installed version.
"""
from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path
from typing import Any

from app.updater.versioning import version_key

CHUNK = 256 * 1024
_SKIP_PARTS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in _SKIP_PARTS for part in rel.parts):
            continue
        yield rel.as_posix(), path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_manifest(root: Path | str) -> dict[str, dict[str, Any]]:
    """Return ``{relative_posix_path: {sha256, size}}`` for *root*."""
    base = Path(root).resolve()
    manifest: dict[str, dict[str, Any]] = {}
    for rel, path in _iter_files(base):
        manifest[rel] = {"sha256": _sha256(path), "size": path.stat().st_size}
    return manifest


def diff_manifests(
    old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """Files added, changed or removed between two manifests."""
    old_keys, new_keys = set(old), set(new)
    added = sorted(new_keys - old_keys)
    removed = sorted(old_keys - new_keys)
    changed = sorted(
        key
        for key in old_keys & new_keys
        if str(old[key].get("sha256")) != str(new[key].get("sha256"))
    )
    return {"added": added, "changed": changed, "removed": removed}


def create_delta_patch(
    old_root: Path | str,
    new_root: Path | str,
    out_zip: Path | str,
    *,
    from_version: str = "",
    to_version: str = "",
) -> dict[str, Any]:
    """Create a delta patch zip from *old_root* to *new_root*; returns stats."""
    old_base = Path(old_root).resolve()
    new_base = Path(new_root).resolve()
    out = Path(out_zip)
    out.parent.mkdir(parents=True, exist_ok=True)
    old_manifest = file_manifest(old_base)
    new_manifest = file_manifest(new_base)
    diff = diff_manifests(old_manifest, new_manifest)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted(diff["added"] + diff["changed"]):
            zf.write(new_base / rel, arcname=f"files/{rel}")
        manifest = {
            "format": 1,
            "from_version": version_key(from_version) or str(from_version or ""),
            "to_version": version_key(to_version) or str(to_version or ""),
            **diff,
            "hashes": {rel: new_manifest[rel] for rel in sorted(set(diff["added"] + diff["changed"]))},
            "removed": [
                {"path": rel, "sha256": old_manifest[rel]["sha256"]} for rel in diff["removed"]
            ],
        }
        zf.writestr("delta.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    stats = {
        "path": str(out),
        "size_bytes": out.stat().st_size,
        "added": len(diff["added"]),
        "changed": len(diff["changed"]),
        "removed": len(diff["removed"]),
        "files": len(diff["added"]) + len(diff["changed"]),
    }
    return stats


def _safe_member_path(root: Path, rel: str) -> Path:
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"Refusing path outside target directory: {rel}") from exc
    return candidate


def read_delta_manifest(patch_zip: Path | str) -> dict[str, Any]:
    with zipfile.ZipFile(patch_zip, "r") as zf:
        data = json.loads(zf.read("delta.json").decode("utf-8"))
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("Unsupported delta patch format.")
    return data


def apply_delta_patch(
    target_dir: Path | str,
    patch_zip: Path | str,
    *,
    dry_run: bool = False,
    expected_to_version: str = "",
) -> dict[str, Any]:
    """Apply *patch_zip* to *target_dir* after verifying every file hash.

    Nothing is written when any hash check fails (all checks happen first).
    ``dry_run`` returns the plan without touching disk.
    """
    target = Path(target_dir).resolve()
    manifest = read_delta_manifest(patch_zip)
    to_version = str(manifest.get("to_version") or "")
    if expected_to_version:
        if not to_version:
            raise ValueError(
                f"Delta patch has no target version; expected v{expected_to_version}."
            )
        wanted = version_key(expected_to_version) or str(expected_to_version).strip().lstrip("vV")
        actual = version_key(to_version) or to_version.strip().lstrip("vV")
        if actual != wanted:
            raise ValueError(
                f"Delta patch targets v{to_version}, expected v{expected_to_version}."
            )
    hashes: dict[str, dict[str, Any]] = manifest.get("hashes") or {}
    removed = manifest.get("removed") or []
    with zipfile.ZipFile(patch_zip, "r") as zf:
        names = set(zf.namelist())
        # 1. Verify every payload file hash before writing anything.
        for rel, meta in hashes.items():
            member = f"files/{rel}"
            if member not in names:
                raise ValueError(f"Delta patch is missing payload file: {rel}")
            digest = hashlib.sha256(zf.read(member)).hexdigest()
            if digest.lower() != str(meta.get("sha256", "")).lower():
                raise ValueError(f"Hash mismatch inside delta patch for {rel}")
        for item in removed:
            rel = str(item.get("path") or "")
            expected = str(item.get("sha256") or "").lower()
            existing = _safe_member_path(target, rel)
            if existing.is_file() and expected:
                if _sha256(existing).lower() != expected:
                    raise ValueError(
                        f"Local file changed since the baseline: {rel}; "
                        "use the full installer instead."
                    )
        plan = {
            "to_version": to_version,
            "write": sorted(hashes),
            "remove": [str(item.get("path") or "") for item in removed],
        }
        if dry_run:
            return {**plan, "applied": False, "dry_run": True}
        # 2. Remove deleted files, then write/replace changed files.
        for rel in plan["remove"]:
            path = _safe_member_path(target, rel)
            if path.is_file():
                path.unlink()
        for rel in plan["write"]:
            path = _safe_member_path(target, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".delta.tmp")
            tmp.write_bytes(zf.read(f"files/{rel}"))
            os.replace(tmp, path)
    return {**plan, "applied": True, "dry_run": False}
