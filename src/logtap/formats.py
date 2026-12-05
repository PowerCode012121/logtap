"""Streaming log format parsers and auto-detection."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import re
from typing import Iterable, Iterator

from logtap.errors import InputFormatError
from logtap.types import LogRecord, parse_timestamp


_TS_CANDIDATE_KEYS = (
    "timestamp",
    "@timestamp",
    "ts",
    "time",
    "datetime",
    "date",
    "created_at",
)

_MSG_CANDIDATE_KEYS = ("message", "msg", "log", "body", "event")

_CLF_RE = re.compile(
    r'^(\S+)\s+(\S+)\s+(\S+)\s+\[([^\]]+)\]\s+"([^"]*)"\s+(\d{3}|-)\s+(\d+|-)'
    r'(?:\s+"([^"]*)"\s+"([^"]*)")?\s*$'
)

_RFC5424_RE = re.compile(
    r"^<(\d{1,3})>(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+"
    r"(?:\[.*?\]|-)\s*(.*)$"
)

_RFC3164_RE = re.compile(
    r"^(?:<(\d{1,3})>)?([A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(\S+)\s+([^\s\[:]+)(?:\[(\d+)\])?:\s*(.*)$"
)

_SEVERITY_NAMES: tuple[str, ...] = (
    "emerg",
    "alert",
    "crit",
    "err",
    "warn",
    "notice",
    "info",
    "debug",
)

_LOGFMT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


class LogParser(ABC):
    """Abstract streaming line parser."""

    name: str = "base"

    @abstractmethod
    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        """Parse a single line into a LogRecord, returning None for empty lines."""


def _infer_scalar(token: str) -> str | int | float | bool | None:
    lower = token.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in {"null", "nil"}:
        return None
    if re.fullmatch(r"[+-]?\d+", token):
        try:
            return int(token)
        except ValueError:
            return token
    if re.fullmatch(r"[+-]?(?:\d+\.\d+|\d+[eE][+-]?\d+|\d+\.\d+[eE][+-]?\d+)", token):
        try:
            return float(token)
        except ValueError:
            return token
    return token


def _extract_timestamp(fields: dict[str, object]) -> float | None:
    for key in _TS_CANDIDATE_KEYS:
        if key in fields:
            ts = parse_timestamp(fields[key])
            if ts is not None:
                return ts
    return None


class JsonLinesParser(LogParser):
    """Parses newline-delimited JSON objects."""

    name = "jsonl"

    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        stripped = line.strip()
        if not stripped:
            return None
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            if strict:
                raise InputFormatError(f"{source}:{line_no}: invalid JSON: {exc}") from exc
            return LogRecord(
                fields={"message": stripped, "_parse_error": "invalid_json"},
                raw=line.rstrip("\r\n"),
                timestamp=None,
                line_no=line_no,
                source=source,
            )

        if not isinstance(obj, dict):
            if strict:
                raise InputFormatError(f"{source}:{line_no}: expected JSON object")
            return LogRecord(
                fields={"value": obj, "message": stripped},
                raw=line.rstrip("\r\n"),
                timestamp=None,
                line_no=line_no,
                source=source,
            )

        ts = _extract_timestamp(obj)
        return LogRecord(
            fields=obj,
            raw=line.rstrip("\r\n"),
            timestamp=ts,
            line_no=line_no,
            source=source,
        )


def parse_logfmt_pairs(text: str) -> tuple[dict[str, object], int]:
    """Parse logfmt key=value pairs with quoted/escaped strings. Returns (fields, pair_count)."""
    fields: dict[str, object] = {}
    pair_count = 0
    n = len(text)
    i = 0

    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break

        key_start = i
        while i < n and not text[i].isspace() and text[i] != "=":
            i += 1
        key = text[key_start:i]

        if i >= n or text[i] != "=":
            if _LOGFMT_KEY_RE.match(key):
                fields[key] = True
            continue

        i += 1  # consume '='
        if not key:
            continue

        if i < n and text[i] == '"':
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    if nxt == "n":
                        buf.append("\n")
                    elif nxt == "t":
                        buf.append("\t")
                    elif nxt == "r":
                        buf.append("\r")
                    else:
                        buf.append(nxt)
                    i += 2
                    continue
                if ch == '"':
                    closed = True
                    i += 1
                    break
                buf.append(ch)
                i += 1
            if not closed and len(buf) == 0:
                fields[key] = ""
            else:
                fields[key] = "".join(buf)
            pair_count += 1
        else:
            val_start = i
            while i < n and not text[i].isspace():
                i += 1
            raw_val = text[val_start:i]
            fields[key] = _infer_scalar(raw_val)
            pair_count += 1

    return fields, pair_count


class LogfmtParser(LogParser):
    """Parses logfmt key=value structured lines."""

    name = "logfmt"

    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        stripped = line.strip()
        if not stripped:
            return None

        fields, pairs = parse_logfmt_pairs(stripped)
        if pairs == 0:
            if strict:
                raise InputFormatError(f"{source}:{line_no}: no logfmt key=value pairs")
            return LogRecord(
                fields={"message": stripped, "_parse_error": "invalid_logfmt"},
                raw=line.rstrip("\r\n"),
                timestamp=None,
                line_no=line_no,
                source=source,
            )

        ts = _extract_timestamp(fields)
        return LogRecord(
            fields=fields,
            raw=line.rstrip("\r\n"),
            timestamp=ts,
            line_no=line_no,
            source=source,
        )


class CommonLogParser(LogParser):
    """Parses Apache/Nginx Common and Combined HTTP access log lines."""

    name = "clf"

    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        stripped = line.strip()
        if not stripped:
            return None

        match = _CLF_RE.match(stripped)
        if not match:
            if strict:
                raise InputFormatError(f"{source}:{line_no}: invalid CLF/Combined log line")
            return LogRecord(
                fields={"message": stripped, "_parse_error": "invalid_clf"},
                raw=line.rstrip("\r\n"),
                timestamp=None,
                line_no=line_no,
                source=source,
            )

        ip, ident, user, ts_str, req, status_str, bytes_str, referer, ua = match.groups()
        req_parts = req.split()
        method = req_parts[0] if len(req_parts) >= 1 else ""
        path = req_parts[1] if len(req_parts) >= 2 else ""
        protocol = req_parts[2] if len(req_parts) >= 3 else ""

        fields: dict[str, object] = {
            "ip": ip,
            "ident": None if ident == "-" else ident,
            "user": None if user == "-" else user,
            "time": ts_str,
            "request": req,
            "method": method,
            "path": path,
            "protocol": protocol,
            "status": None if status_str == "-" else int(status_str),
            "bytes": None if bytes_str == "-" else int(bytes_str),
            "message": f"{method} {path} -> {status_str}".strip(),
        }
        if referer is not None:
            fields["referer"] = None if referer == "-" else referer
        if ua is not None:
            fields["user_agent"] = None if ua == "-" else ua

        ts = parse_timestamp(ts_str)
        return LogRecord(
            fields=fields,
            raw=line.rstrip("\r\n"),
            timestamp=ts,
            line_no=line_no,
            source=source,
        )


class SyslogParser(LogParser):
    """Parses RFC 5424 and BSD RFC 3164 syslog lines."""

    name = "syslog"

    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        stripped = line.strip()
        if not stripped:
            return None

        m5424 = _RFC5424_RE.match(stripped)
        if m5424:
            pri_str, version, ts_str, host, app, pid, msgid, msg = m5424.groups()
            pri = int(pri_str)
            severity = pri & 0x07
            facility = pri >> 3
            fields: dict[str, object] = {
                "facility": facility,
                "severity": severity,
                "level": _SEVERITY_NAMES[severity],
                "version": int(version),
                "time": ts_str,
                "host": None if host == "-" else host,
                "app": None if app == "-" else app,
                "pid": None if pid == "-" else (int(pid) if pid.isdigit() else pid),
                "msgid": None if msgid == "-" else msgid,
                "message": msg,
            }
            return LogRecord(
                fields=fields,
                raw=line.rstrip("\r\n"),
                timestamp=parse_timestamp(ts_str),
                line_no=line_no,
                source=source,
            )

        m3164 = _RFC3164_RE.match(stripped)
        if m3164:
            pri_str, ts_str, host, app, pid, msg = m3164.groups()
            fields = {
                "time": ts_str,
                "host": host,
                "app": app,
                "pid": int(pid) if pid and pid.isdigit() else pid,
                "message": msg,
            }
            if pri_str is not None:
                pri = int(pri_str)
                severity = pri & 0x07
                fields["facility"] = pri >> 3
                fields["severity"] = severity
                fields["level"] = _SEVERITY_NAMES[severity]
            return LogRecord(
                fields=fields,
                raw=line.rstrip("\r\n"),
                timestamp=parse_timestamp(ts_str),
                line_no=line_no,
                source=source,
            )

        if strict:
            raise InputFormatError(f"{source}:{line_no}: invalid syslog line")
        return LogRecord(
            fields={"message": stripped, "_parse_error": "invalid_syslog"},
            raw=line.rstrip("\r\n"),
            timestamp=None,
            line_no=line_no,
            source=source,
        )


class TextParser(LogParser):
    """Fallback parser extracting leading ISO timestamp/level and raw message."""

    name = "text"

    _PREFIX_RE = re.compile(
        r"^(?:(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+)?"
        r"(?:\[?(TRACE|DEBUG|INFO|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL)\]?\s+)?(.*)$",
        re.IGNORECASE,
    )

    def parse_line(
        self,
        line: str,
        *,
        line_no: int = 0,
        source: str = "<stream>",
        strict: bool = False,
    ) -> LogRecord | None:
        stripped = line.rstrip("\r\n")
        if not stripped.strip():
            return None
        match = self._PREFIX_RE.match(stripped.strip())
        fields: dict[str, object] = {}
        ts: float | None = None
        if match:
            ts_str, level, body = match.groups()
            if ts_str:
                fields["time"] = ts_str
                ts = parse_timestamp(ts_str)
            if level:
                fields["level"] = level.lower()
            fields["message"] = body if body else stripped.strip()
        else:
            fields["message"] = stripped.strip()
        return LogRecord(
            fields=fields,
            raw=stripped,
            timestamp=ts,
            line_no=line_no,
            source=source,
        )


PARSERS: dict[str, LogParser] = {
    "jsonl": JsonLinesParser(),
    "logfmt": LogfmtParser(),
    "clf": CommonLogParser(),
    "syslog": SyslogParser(),
    "text": TextParser(),
}


def get_parser(fmt: str) -> LogParser:
    key = fmt.lower()
    if key not in PARSERS:
        raise ValueError(f"unsupported format {fmt!r}; expected one of: auto, {', '.join(PARSERS)}")
    return PARSERS[key]


class FormatDetector:
    """Probes initial non-empty lines to pick the highest-confidence parser."""

    def __init__(self, probe_limit: int = 20) -> None:
        self.probe_limit = max(1, probe_limit)

    def detect_parser(self, sample_lines: list[str]) -> LogParser:
        non_empty = [ln.strip() for ln in sample_lines if ln.strip()]
        if not non_empty:
            return PARSERS["text"]

        scores: dict[str, int] = {
            "jsonl": 0,
            "clf": 0,
            "syslog": 0,
            "logfmt": 0,
            "text": 0,
        }

        for ln in non_empty:
            if ln.startswith("{") and ln.endswith("}"):
                try:
                    if isinstance(json.loads(ln), dict):
                        scores["jsonl"] += 3
                        continue
                except json.JSONDecodeError:
                    pass
            if _CLF_RE.match(ln):
                scores["clf"] += 3
                continue
            if _RFC5424_RE.match(ln) or _RFC3164_RE.match(ln):
                scores["syslog"] += 3
                continue
            _, pairs = parse_logfmt_pairs(ln)
            if pairs >= 2:
                scores["logfmt"] += 2
                continue
            scores["text"] += 1

        winner = max(scores, key=lambda k: scores[k])
        if scores[winner] == 0:
            return PARSERS["text"]
        return PARSERS[winner]

    def parse_stream(
        self,
        lines: Iterable[str],
        *,
        fmt: str = "auto",
        source: str = "<stream>",
        strict: bool = False,
    ) -> Iterator[LogRecord]:
        if fmt != "auto":
            parser = get_parser(fmt)
            for idx, line in enumerate(lines, start=1):
                rec = parser.parse_line(line, line_no=idx, source=source, strict=strict)
                if rec is not None:
                    yield rec
            return

        buffered: list[tuple[int, str]] = []
        non_empty_samples: list[str] = []
        iterator = iter(lines)
        for idx, line in enumerate(iterator, start=1):
            buffered.append((idx, line))
            if line.strip():
                non_empty_samples.append(line)
                if len(non_empty_samples) >= self.probe_limit:
                    break

        parser = self.detect_parser(non_empty_samples)
        for idx, line in buffered:
            rec = parser.parse_line(line, line_no=idx, source=source, strict=strict)
            if rec is not None:
                yield rec

        start_idx = buffered[-1][0] + 1 if buffered else 1
        for idx, line in enumerate(iterator, start=start_idx):
            rec = parser.parse_line(line, line_no=idx, source=source, strict=strict)
            if rec is not None:
                yield rec
