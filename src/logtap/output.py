"""Output formatters for table, JSONL, CSV, Markdown, and raw rendering."""

from __future__ import annotations

import csv
import io
import json
import os
import sys
from typing import Any, Iterable, TextIO

from logtap.types import LogRecord


_MAX_COL_WIDTH = 56


def _should_color(stream: TextIO, no_color: bool) -> bool:
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    return hasattr(stream, "isatty") and stream.isatty()


def _format_cell(val: Any) -> str:
    if val is None:
        return "-"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.4f}".rstrip("0").rstrip(".")
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return str(val)


def _truncate(text: str, limit: int = _MAX_COL_WIDTH) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _collect_columns(records: list[LogRecord]) -> list[str]:
    columns: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for key in rec.fields:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    return columns


def _is_numeric_column(records: list[LogRecord], col: str) -> bool:
    has_val = False
    for rec in records:
        val = rec.fields.get(col)
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return False
        has_val = True
    return has_val


def render_table(
    records: list[LogRecord],
    *,
    color: bool = False,
) -> str:
    if not records:
        return "(0 rows)"
    cols = _collect_columns(records)
    if not cols:
        return "\n".join(rec.raw for rec in records)

    numeric_cols = {c for c in cols if _is_numeric_column(records, c)}
    rows_str: list[list[str]] = []
    widths = [len(c) for c in cols]

    for rec in records:
        row = [_truncate(_format_cell(rec.fields.get(c))) for c in cols]
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
        rows_str.append(row)

    def _pad(val: str, width: int, col_name: str) -> str:
        return val.rjust(width) if col_name in numeric_cols else val.ljust(width)

    header = "  ".join(_pad(c, widths[i], c) for i, c in enumerate(cols))
    sep = "  ".join("-" * widths[i] for i in range(len(cols)))
    if color:
        header = f"\x1b[1;36m{header}\x1b[0m"
        sep = f"\x1b[2m{sep}\x1b[0m"

    lines = [header, sep]
    for row in rows_str:
        lines.append("  ".join(_pad(row[i], widths[i], cols[i]) for i in range(len(cols))))
    return "\n".join(lines)


def render_markdown(records: list[LogRecord]) -> str:
    if not records:
        return "_0 rows_"
    cols = _collect_columns(records)
    if not cols:
        return ""
    header = "| " + " | ".join(cols) + " |"
    align = "| " + " | ".join(
        "---:" if _is_numeric_column(records, c) else "---" for c in cols
    ) + " |"
    lines = [header, align]
    for rec in records:
        cells = [_format_cell(rec.fields.get(c)).replace("|", "\\|") for c in cols]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def render_csv(records: list[LogRecord]) -> str:
    if not records:
        return ""
    cols = _collect_columns(records)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(cols)
    for rec in records:
        row = []
        for c in cols:
            val = rec.fields.get(c)
            if val is None:
                row.append("")
            elif isinstance(val, (dict, list)):
                row.append(json.dumps(val, ensure_ascii=False))
            else:
                row.append(str(val))
        writer.writerow(row)
    return buf.getvalue().rstrip("\n")


def write_output(
    records: Iterable[LogRecord],
    *,
    output_format: str = "table",
    stream: TextIO | None = None,
    no_color: bool = False,
) -> int:
    """Write formatted records to stream. Streams JSONL/raw without full buffering."""
    out = stream if stream is not None else sys.stdout
    fmt = output_format.lower()

    if fmt == "jsonl":
        count = 0
        for rec in records:
            out.write(json.dumps(rec.fields, ensure_ascii=False, default=str) + "\n")
            count += 1
        return count

    if fmt == "raw":
        count = 0
        for rec in records:
            text = rec.raw if rec.raw else json.dumps(rec.fields, ensure_ascii=False, default=str)
            out.write(text + "\n")
            count += 1
        return count

    materialized = list(records)
    if fmt == "table":
        out.write(render_table(materialized, color=_should_color(out, no_color)) + "\n")
    elif fmt == "markdown":
        out.write(render_markdown(materialized) + "\n")
    elif fmt == "csv":
        rendered = render_csv(materialized)
        if rendered:
            out.write(rendered + "\n")
    else:
        raise ValueError(f"unknown output format {output_format!r}")
    return len(materialized)
