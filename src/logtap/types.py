"""Core record types, unit literals, path resolution, and timestamp parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Mapping


class Duration(float):
    """Numeric duration stored in seconds."""


class ByteSize(int):
    """Numeric byte count stored in bytes."""


_DURATION_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(ns|us|µs|ms|s|m|h|d)\s*$",
    re.IGNORECASE,
)

_DURATION_FACTORS: dict[str, float] = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}

_SIZE_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(b|kb|mb|gb|tb|kib|mib|gib|tib)\s*$",
    re.IGNORECASE,
)

_SIZE_FACTORS: dict[str, int] = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}

_PATH_SEG_RE = re.compile(r"([^\.\[\]]+)|\[(\d+)\]")

_CLF_MONTHS: dict[str, int] = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}

_CLF_TS_RE = re.compile(
    r"^(\d{2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2})(?:\s+([+-]\d{4}))?$"
)

_SYSLOG_BSD_TS_RE = re.compile(
    r"^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})$"
)

_ISO_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)


@dataclass(slots=True)
class LogRecord:
    """Normalized representation of a single log event."""

    fields: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    timestamp: float | None = None
    line_no: int = 0
    source: str = "<stream>"

    def clone(self) -> LogRecord:
        return LogRecord(
            fields=dict(self.fields),
            raw=self.raw,
            timestamp=self.timestamp,
            line_no=self.line_no,
            source=self.source,
        )


def parse_duration(text: str) -> Duration:
    """Parse a duration literal such as '250ms' or '1.5h' into seconds."""
    match = _DURATION_RE.match(text)
    if not match:
        raise ValueError(f"invalid duration literal: {text!r}")
    amount = float(match.group(1))
    unit = match.group(2).lower()
    return Duration(amount * _DURATION_FACTORS[unit])


def parse_size(text: str) -> ByteSize:
    """Parse a byte-size literal such as '64KB' or '2MiB' into bytes."""
    match = _SIZE_RE.match(text)
    if not match:
        raise ValueError(f"invalid size literal: {text!r}")
    amount = float(match.group(1))
    unit = match.group(2).lower()
    return ByteSize(int(round(amount * _SIZE_FACTORS[unit])))


def try_parse_duration(text: str) -> Duration | None:
    if not isinstance(text, str):
        return None
    match = _DURATION_RE.match(text)
    if not match:
        return None
    return Duration(float(match.group(1)) * _DURATION_FACTORS[match.group(2).lower()])


def try_parse_size(text: str) -> ByteSize | None:
    if not isinstance(text, str):
        return None
    match = _SIZE_RE.match(text)
    if not match:
        return None
    return ByteSize(int(round(float(match.group(1)) * _SIZE_FACTORS[match.group(2).lower()])))


def parse_timestamp(value: Any) -> float | None:
    """Convert common timestamp representations to UTC Unix epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1e17:
            return num / 1e9
        if num > 1e14:
            return num / 1e6
        if num > 1e11:
            return num / 1e3
        return num
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    if text.isdigit():
        return parse_timestamp(int(text))

    iso_match = _ISO_TS_RE.match(text)
    if iso_match:
        date_part, time_part, frac_part, tz_part = iso_match.groups()
        frac = f".{frac_part[:6]}" if frac_part else ""
        if tz_part == "Z" or tz_part is None:
            tz_norm = "+00:00"
        elif len(tz_part) == 5:
            tz_norm = f"{tz_part[:3]}:{tz_part[3:]}"
        else:
            tz_norm = tz_part
        try:
            dt = datetime.fromisoformat(f"{date_part}T{time_part}{frac}{tz_norm}")
            return dt.timestamp()
        except ValueError:
            return None

    clf_match = _CLF_TS_RE.match(text)
    if clf_match:
        day, mon_str, year, hour, minute, second, offset = clf_match.groups()
        month = _CLF_MONTHS.get(mon_str)
        if month is None:
            return None
        tz_str = f"{offset[:3]}:{offset[3:]}" if offset else "+00:00"
        try:
            dt = datetime.fromisoformat(
                f"{int(year):04d}-{month:02d}-{int(day):02d}T"
                f"{int(hour):02d}:{int(minute):02d}:{int(second):02d}{tz_str}"
            )
            return dt.timestamp()
        except ValueError:
            return None

    syslog_match = _SYSLOG_BSD_TS_RE.match(text)
    if syslog_match:
        mon_str, day, hour, minute, second = syslog_match.groups()
        month = _CLF_MONTHS.get(mon_str)
        if month is None:
            return None
        year = datetime.now(timezone.utc).year
        try:
            dt = datetime(
                year,
                month,
                int(day),
                int(hour),
                int(minute),
                int(second),
                tzinfo=timezone.utc,
            )
            return dt.timestamp()
        except ValueError:
            return None

    return None


def format_timestamp(ts: float) -> str:
    """Format Unix epoch seconds as an ISO-8601 UTC string."""
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    if dt.microsecond:
        ms = dt.microsecond // 1000
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_path(fields: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve a flat key or dotted/indexed field path (e.g. 'http.headers[0].name')."""
    if path in fields:
        return True, fields[path]

    if "." not in path and "[" not in path:
        return False, None

    current: Any = fields
    pos = 0
    for match in _PATH_SEG_RE.finditer(path):
        if match.start() != pos and path[pos] != ".":
            return False, None
        pos = match.end()
        key, idx_str = match.groups()
        if key is not None:
            if isinstance(current, Mapping) and key in current:
                current = current[key]
            else:
                return False, None
        elif idx_str is not None:
            idx = int(idx_str)
            if isinstance(current, (list, tuple)) and 0 <= idx < len(current):
                current = current[idx]
            else:
                return False, None

    if pos != len(path):
        return False, None
    return True, current


def set_path(fields: dict[str, Any], path: str, value: Any) -> None:
    """Assign a value to a flat key or dotted path."""
    if "." not in path or path in fields:
        fields[path] = value
        return
    parts = path.split(".")
    target: dict[str, Any] = fields
    for part in parts[:-1]:
        existing = target.get(part)
        if not isinstance(existing, dict):
            existing = {}
            target[part] = existing
        target = existing
    target[parts[-1]] = value


def coerce_number(value: Any) -> float | None:
    """Convert numeric scalars and numeric/unit strings to float when unambiguous."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            dur = try_parse_duration(text)
            if dur is not None:
                return float(dur)
            sz = try_parse_size(text)
            if sz is not None:
                return float(sz)
            return None
    return None
