"""
Time tools for the agent.
The model can look at the real current date/time in any timezone and do date
arithmetic (add/subtract durations, diff two datetimes, convert timezones).
Uses only the Python standard library (zoneinfo), no network or API key.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from agent.tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

_OFFSET_RE = re.compile(r"^([+-])(\d{1,2}):?(\d{2})$")
_FMT = "%A, %Y-%m-%d %H:%M:%S"


def _format_offset(td: timedelta) -> str:
    total = int(td.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def _resolve_tz(name: Optional[str]) -> tzinfo:
    raw = (name or "").strip()
    if not raw or raw.lower() in ("local", "system"):
        return _local_tz()
    if raw.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = _OFFSET_RE.match(raw)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, minutes = int(m.group(2)), int(m.group(3))
        if hours > 23 or minutes > 59:
            raise ValueError(f"Invalid UTC offset: {raw}")
        return timezone(sign * timedelta(hours=hours, minutes=minutes))
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(raw)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"Unknown timezone '{raw}'. Use an IANA name like 'Asia/Tehran', "
            "'UTC', or an offset like '+03:30'."
        ) from exc


def _parse_datetime(value: Optional[str], tz: tzinfo, *, default_now: bool = True) -> datetime:
    raw = (value or "").strip()
    low = raw.lower()
    if not raw or low == "now":
        if default_now:
            return datetime.now(tz)
        raise ValueError("A datetime value is required.")
    if low == "today":
        return datetime.now(tz)
    if low == "tomorrow":
        return datetime.now(tz) + timedelta(days=1)
    if low == "yesterday":
        return datetime.now(tz) - timedelta(days=1)

    iso = raw
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    dt: Optional[datetime] = None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y/%m/%d",
            "%d-%m-%Y %H:%M",
            "%d-%m-%Y",
        ):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        raise ValueError(
            f"Could not parse datetime '{raw}'. Use ISO format like '2026-12-26 16:30' "
            "or '2026-12-26T16:30:00+03:30'."
        )
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _describe(dt: datetime, tz_name: str) -> dict:
    offset = dt.utcoffset() or timedelta(0)
    return {
        "iso": dt.isoformat(timespec="seconds"),
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M:%S"),
        "formatted": dt.strftime(_FMT),
        "weekday": dt.strftime("%A"),
        "timezone": tz_name or dt.tzname() or "local",
        "utc_offset": _format_offset(offset),
        "unix": int(dt.timestamp()),
    }


def _tool_get_current_time(timezone_name: str = "local") -> dict:
    try:
        tz = _resolve_tz(timezone_name)
        now = datetime.now(tz)
        result = {"ok": True, "action": "current_time", **(_describe(now, timezone_name or "local"))}
        return result
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _tool_calculate_time(
    operation: str,
    datetime_value: str = "now",
    target: str = "",
    timezone_name: str = "local",
    target_timezone: str = "",
    days: int = 0,
    hours: int = 0,
    minutes: int = 0,
    seconds: int = 0,
) -> dict:
    """Perform date/time arithmetic. See the tool description for operations."""
    try:
        op = (operation or "").strip().lower()
        tz = _resolve_tz(timezone_name)
        base = _parse_datetime(datetime_value, tz)

        if op in ("add", "subtract"):
            delta = timedelta(
                days=float(days or 0),
                hours=float(hours or 0),
                minutes=float(minutes or 0),
                seconds=float(seconds or 0),
            )
            if op == "subtract":
                delta = -delta
            result_dt = base + delta
            return {
                "ok": True,
                "operation": op,
                "base": _describe(base, timezone_name or "local"),
                "delta_seconds": int(delta.total_seconds()),
                "result": _describe(result_dt, timezone_name or "local"),
            }

        if op == "diff":
            other_tz = _resolve_tz(target_timezone) if target_timezone else tz
            other = _parse_datetime(target, other_tz, default_now=False)
            delta = other - base
            total_seconds = int(delta.total_seconds())
            sign = 1 if total_seconds >= 0 else -1
            abs_secs = abs(total_seconds)
            d, rem = divmod(abs_secs, 86400)
            h, rem = divmod(rem, 3600)
            m, s = divmod(rem, 60)
            parts = []
            if d:
                parts.append(f"{d} day{'s' if d != 1 else ''}")
            if h:
                parts.append(f"{h} hour{'s' if h != 1 else ''}")
            if m:
                parts.append(f"{m} minute{'s' if m != 1 else ''}")
            if s or not parts:
                parts.append(f"{s} second{'s' if s != 1 else ''}")
            human = ("+" if sign > 0 else "-") + " ".join(parts)
            return {
                "ok": True,
                "operation": "diff",
                "from": _describe(base, timezone_name or "local"),
                "to": _describe(other, target_timezone or timezone_name or "local"),
                "total_seconds": total_seconds,
                "total_minutes": round(total_seconds / 60, 2),
                "total_hours": round(total_seconds / 3600, 2),
                "total_days": round(total_seconds / 86400, 2),
                "days": sign * d,
                "hours": sign * h,
                "minutes": sign * m,
                "seconds": sign * s,
                "human": human,
            }

        if op == "convert":
            if not target_timezone.strip():
                raise ValueError("target_timezone is required for convert.")
            target_tz = _resolve_tz(target_timezone)
            converted = base.astimezone(target_tz)
            return {
                "ok": True,
                "operation": "convert",
                "source": _describe(base, timezone_name or "local"),
                "result": _describe(converted, target_timezone),
            }

        return {
            "ok": False,
            "error": f"Unknown operation '{operation}'. Use add, subtract, diff, or convert.",
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def register_all(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="get_current_time",
        description=(
            "Get the real current date and time (with weekday and UTC offset). "
            "Works for the user's local timezone or any IANA timezone such as "
            "'Asia/Tehran', 'UTC', 'America/New_York', or an offset like '+03:30'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "timezone_name": {
                    "type": "string",
                    "description": "IANA timezone name, offset (+03:30), or 'local' (default).",
                    "default": "local",
                },
            },
        },
        run=_tool_get_current_time,
    ))

    registry.register(Tool(
        name="calculate_time",
        description=(
            "Do date/time math. Operations: "
            "'add' / 'subtract' (add days/hours/minutes/seconds to a datetime), "
            "'diff' (difference between datetime and target), "
            "'convert' (convert datetime from timezone_name to target_timezone). "
            "datetime_value defaults to 'now'; accepts ISO strings like '2026-12-26 16:30'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["add", "subtract", "diff", "convert"],
                    "description": "The time calculation to perform.",
                },
                "datetime_value": {"type": "string", "default": "now"},
                "target": {"type": "string", "description": "Second datetime for 'diff'."},
                "timezone_name": {"type": "string", "default": "local"},
                "target_timezone": {"type": "string", "description": "Destination timezone for 'convert' / 'diff'."},
                "days": {"type": "integer", "default": 0},
                "hours": {"type": "integer", "default": 0},
                "minutes": {"type": "integer", "default": 0},
                "seconds": {"type": "integer", "default": 0},
            },
            "required": ["operation"],
        },
        run=_tool_calculate_time,
    ))
