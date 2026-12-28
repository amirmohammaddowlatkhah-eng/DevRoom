#!/usr/bin/env python3
# DevRoom — scripts/build_delta_patch.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Create or verify a DevRoom delta update patch between two directory trees.

Usage:
    # Build a small patch from a previous extracted app tree to the new one
    python scripts/build_delta_patch.py create <old_dir> <new_dir> <out.zip> \
        --from-version 0.0.5 --to-version 0.0.7

    # Inspect a patch (dry run) or apply it to a target tree
    python scripts/build_delta_patch.py apply <target_dir> <patch.zip> [--dry-run]

    # Verify a patch against a fresh copy of the old tree without touching it
    python scripts/build_delta_patch.py verify <old_copy_dir> <patch.zip>

The patch format, SHA-256 checks and refusal to overwrite locally modified
files are implemented in ``app/updater/delta.py`` and covered by tests.  The
release pipeline can upload the resulting zip next to the full installer; the
updater falls back to the full installer when no delta applies.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.updater import delta  # noqa: E402


def _cmd_create(args: argparse.Namespace) -> int:
    stats = delta.create_delta_patch(
        args.old_dir,
        args.new_dir,
        args.out_zip,
        from_version=args.from_version,
        to_version=args.to_version,
    )
    print(
        f"Delta patch written: {stats['path']} "
        f"({stats['size_bytes']} bytes; added={stats['added']} changed={stats['changed']} "
        f"removed={stats['removed']})"
    )
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    result = delta.apply_delta_patch(
        args.target_dir,
        args.patch_zip,
        dry_run=bool(args.dry_run),
        expected_to_version=args.expected_version,
    )
    verb = "Would apply" if result.get("dry_run") else "Applied"
    print(
        f"{verb} delta for v{result.get('to_version') or '?'}: "
        f"write={len(result.get('write') or [])} remove={len(result.get('remove') or [])}"
    )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="devroom-delta-verify-") as tmp:
        copy = Path(tmp) / "target"
        shutil.copytree(args.old_copy_dir, copy)
        delta.apply_delta_patch(copy, args.patch_zip, expected_to_version=args.expected_version)
        print(f"Delta patch verified successfully on a copy of {args.old_copy_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="Create a delta patch zip")
    create.add_argument("old_dir")
    create.add_argument("new_dir")
    create.add_argument("out_zip")
    create.add_argument("--from-version", default="")
    create.add_argument("--to-version", default="")
    create.set_defaults(func=_cmd_create)

    apply_cmd = sub.add_parser("apply", help="Apply a delta patch to a target tree")
    apply_cmd.add_argument("target_dir")
    apply_cmd.add_argument("patch_zip")
    apply_cmd.add_argument("--dry-run", action="store_true")
    apply_cmd.add_argument("--expected-version", default="")
    apply_cmd.set_defaults(func=_cmd_apply)

    verify = sub.add_parser("verify", help="Apply a patch to a temporary copy and report success")
    verify.add_argument("old_copy_dir")
    verify.add_argument("patch_zip")
    verify.add_argument("--expected-version", default="")
    verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (OSError, ValueError) as exc:
        print(f"build_delta_patch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
