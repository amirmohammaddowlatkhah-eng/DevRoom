"""Tests for release/CI ergonomics: smoke test, delta CLI, workflows/templates."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ci_and_release_ergonomics_files_exist():
    required = [
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".pre-commit-config.yaml",
        "ruff.toml",
        "mypy.ini",
        "requirements-dev.txt",
        "scripts/bump_version.py",
        "scripts/build_smoke_test.py",
        "scripts/build_delta_patch.py",
        "app/updater/delta.py",
    ]
    for rel in required:
        path = ROOT / rel
        assert path.is_file() and path.stat().st_size > 0, rel

    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    for needle in ("ruff check", "mypy", "pytest tests", "build_smoke_test.py", "bump_version.py --check"):
        assert needle in ci
    pre_commit = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "ruff" in pre_commit and "build_smoke_test.py" in pre_commit
    ruff_cfg = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    assert "V0.0.1" in ruff_cfg and "exclude" in ruff_cfg
    pr = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    assert "CHANGELOG.md" in pr and "secrets" in pr.lower()

    # Release workflow signs checksums.txt with minisign (key from Secrets)
    # and publishes both the checksums and the detached signature.
    release_yml = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    for needle in (
        "MINISIGN_SECRET_KEY",
        "minisign",
        "checksums.txt.minisig",
        "output/checksums.txt.minisig",
    ):
        assert needle in release_yml, needle
    install_idx = release_yml.index("gh release create")
    assert "output/checksums.txt.minisig" in release_yml[install_idx:]

    # The updater's hardcoded public key must be present in app/version.py.
    from app.version import CHECKSUMS_SIGNATURE_ASSET_NAME, MINISIGN_PUBLIC_KEY

    assert CHECKSUMS_SIGNATURE_ASSET_NAME == "checksums.txt.minisig"
    assert "untrusted comment: minisign public key" in MINISIGN_PUBLIC_KEY
    assert len(MINISIGN_PUBLIC_KEY.strip().splitlines()) == 2


def test_build_smoke_test_passes():
    smoke = _load_script("build_smoke_test")
    ok, errors = smoke.run_smoke_test()
    assert ok, errors


def test_delta_patch_cli_create_apply_verify(tmp_path):
    tool = _load_script("build_delta_patch")
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "app.txt").write_text("v1", encoding="utf-8")
    (new / "app.txt").write_text("v2", encoding="utf-8")
    (new / "added.txt").write_text("new", encoding="utf-8")
    patch = tmp_path / "dist" / "delta.zip"

    assert tool.main(["create", str(old), str(new), str(patch), "--from-version", "0.0.4", "--to-version", "0.0.5"]) == 0
    assert patch.is_file()

    target = tmp_path / "target"
    import shutil

    shutil.copytree(old, target)
    assert tool.main(["apply", str(target), str(patch), "--dry-run"]) == 0
    assert (target / "app.txt").read_text(encoding="utf-8") == "v1"
    assert tool.main(["apply", str(target), str(patch), "--expected-version", "0.0.5"]) == 0
    assert (target / "app.txt").read_text(encoding="utf-8") == "v2"
    assert (target / "added.txt").read_text(encoding="utf-8") == "new"

    assert tool.main(["verify", str(old), str(patch)]) == 0
    # A wrong expected version is reported as a clean failure, not a traceback.
    assert tool.main(["apply", str(old), str(patch), "--expected-version", "9.9.9"]) == 1
