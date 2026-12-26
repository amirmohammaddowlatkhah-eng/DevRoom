"""Tests for partial file editing, file creation and time tools."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.tools import file_tools, scope, time_tools  # noqa: E402


@pytest.fixture(autouse=True)
def _sandbox_project_root(tmp_path):
    """Direct tool-function tests run inside a temporary project root."""
    with scope.project_root_scope(tmp_path):
        yield


def test_apply_edit_only_changes_matching_snippet(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")

    res = file_tools._tool_apply_edit(str(target), "b = 2", "b = 20")

    assert res["ok"] is True
    assert res["replacements"] == 1
    assert target.read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 3\n"


def test_apply_edit_occurrence_and_replace_all(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\nx = 1\nx = 1\n", encoding="utf-8")

    res = file_tools._tool_apply_edit(str(target), "x = 1", "x = 2", occurrence=2)
    assert res["ok"] is True
    assert target.read_text(encoding="utf-8") == "x = 1\nx = 2\nx = 1\n"

    res = file_tools._tool_apply_edit(str(target), "x = 1", "x = 3", replace_all=True)
    assert res["ok"] is True
    assert res["replacements"] == 2
    assert target.read_text(encoding="utf-8") == "x = 3\nx = 2\nx = 3\n"

    bad = file_tools._tool_apply_edit(str(target), "missing", "y")
    assert bad["ok"] is False


def test_edit_file_lines_replaces_only_requested_lines(tmp_path):
    target = tmp_path / "big.py"
    target.write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")

    res = file_tools._tool_edit_file_lines(
        str(target), start_line=3, end_line=4, new_content="NEW3\nNEW4\n"
    )

    assert res["ok"] is True
    assert res["lines_before"] == 5
    assert res["lines_after"] == 5
    assert target.read_text(encoding="utf-8") == "line1\nline2\nNEW3\nNEW4\nline5\n"


def test_edit_file_lines_insert_and_append(tmp_path):
    target = tmp_path / "grow.py"
    target.write_text("a\nb\n", encoding="utf-8")

    # Insert before line 2: end_line = start_line - 1
    res = file_tools._tool_edit_file_lines(
        str(target), start_line=2, end_line=1, new_content="inserted"
    )
    assert res["ok"] is True
    assert target.read_text(encoding="utf-8") == "a\ninserted\nb\n"

    # Append after the last line: start_line = total + 1
    res = file_tools._tool_edit_file_lines(
        str(target), start_line=4, end_line=3, new_content="tail\n"
    )
    assert res["ok"] is True
    assert target.read_text(encoding="utf-8") == "a\ninserted\nb\ntail\n"


def test_edit_file_lines_rejects_bad_range(tmp_path):
    target = tmp_path / "x.py"
    target.write_text("a\nb\n", encoding="utf-8")
    res = file_tools._tool_edit_file_lines(str(target), start_line=9, end_line=10, new_content="x")
    assert res["ok"] is False
    res = file_tools._tool_edit_file_lines(str(target), start_line=2, end_line=99, new_content="x")
    assert res["ok"] is False


def test_create_file_tool_and_overwrite(tmp_path):
    target = tmp_path / "dir" / "new.txt"
    res = file_tools._tool_create_file(str(target), "hello")
    assert res["ok"] is True
    assert target.read_text(encoding="utf-8") == "hello"

    dup = file_tools._tool_create_file(str(target), "other")
    assert dup["ok"] is False

    over = file_tools._tool_create_file(str(target), "updated", overwrite=True)
    assert over["ok"] is True
    assert target.read_text(encoding="utf-8") == "updated"


def test_get_current_time_in_timezone():
    res = time_tools._tool_get_current_time("UTC")
    assert res["ok"] is True
    assert res["utc_offset"] == "+00:00"
    assert res["time"] and res["date"] and res["weekday"]
    assert res["iso"].endswith("+00:00")

    tehran = time_tools._tool_get_current_time("Asia/Tehran")
    assert tehran["ok"] is True
    assert tehran["utc_offset"] in ("+03:30", "+04:30")

    bad = time_tools._tool_get_current_time("Not/AZone")
    assert bad["ok"] is False


def test_calculate_time_add_subtract_diff_convert():
    added = time_tools._tool_calculate_time(
        "add", datetime_value="2026-12-26 10:00", timezone_name="UTC", days=2, hours=3, minutes=30
    )
    assert added["ok"] is True
    assert added["result"]["iso"] == "2026-12-28T13:30:00+00:00"

    sub = time_tools._tool_calculate_time(
        "subtract", datetime_value="2026-12-26 10:00", timezone_name="UTC", hours=12
    )
    assert sub["result"]["iso"] == "2026-12-25T22:00:00+00:00"

    diff = time_tools._tool_calculate_time(
        "diff",
        datetime_value="2026-12-26 10:00",
        target="2026-12-28 13:30",
        timezone_name="UTC",
    )
    assert diff["ok"] is True
    assert diff["total_seconds"] == 2 * 86400 + 3 * 3600 + 30 * 60
    assert diff["days"] == 2
    assert diff["hours"] == 3
    assert diff["minutes"] == 30
    assert diff["human"] == "+2 days 3 hours 30 minutes"

    conv = time_tools._tool_calculate_time(
        "convert",
        datetime_value="2026-12-26T10:00:00+00:00",
        timezone_name="UTC",
        target_timezone="Asia/Tehran",
    )
    assert conv["ok"] is True
    assert conv["result"]["iso"] == "2026-12-26T13:30:00+03:30"

    unknown = time_tools._tool_calculate_time("explode")
    assert unknown["ok"] is False
