"""Streaming query execution engine and input stream handling."""

from __future__ import annotations

from collections import Counter, deque
from contextlib import ExitStack
from functools import lru_cache
import gzip
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Iterator, Sequence, TextIO

from logtap.drain import DrainMiner
from logtap.dsl import (
    BinaryExpr,
    CallExpr,
    ClusterStage,
    DedupStage,
    EvalStage,
    ExcludeStage,
    Expr,
    FieldExpr,
    LimitStage,
    ListExpr,
    LiteralExpr,
    QueryPlan,
    RegexExpr,
    SelectStage,
    SortStage,
    Stage,
    StatsStage,
    TimechartStage,
    TopStage,
    UnaryExpr,
    WhereStage,
    parse_query,
)
from logtap.errors import EvaluationError
from logtap.formats import FormatDetector
from logtap.stats import AggregatorGroup
from logtap.types import (
    ByteSize,
    Duration,
    LogRecord,
    coerce_number,
    resolve_path,
    set_path,
    try_parse_duration,
    try_parse_size,
)


@lru_cache(maxsize=256)
def _compile_regex(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise EvaluationError(f"invalid regex pattern {pattern!r}: {exc}") from exc


def _strict_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, Duration) and isinstance(b, str):
        parsed = try_parse_duration(b)
        return parsed is not None and float(a) == float(parsed)
    if isinstance(b, Duration) and isinstance(a, str):
        parsed = try_parse_duration(a)
        return parsed is not None and float(parsed) == float(b)
    if isinstance(a, ByteSize) and isinstance(b, str):
        parsed_sz = try_parse_size(b)
        return parsed_sz is not None and int(a) == int(parsed_sz)
    if isinstance(b, ByteSize) and isinstance(a, str):
        parsed_sz = try_parse_size(a)
        return parsed_sz is not None and int(parsed_sz) == int(b)
    return bool(a == b)


def _normalize_for_order(left: Any, right: Any) -> tuple[Any, Any] | None:
    if left is None or right is None:
        return None
    if isinstance(left, bool) or isinstance(right, bool):
        return None
    if isinstance(left, Duration) and isinstance(right, str):
        parsed = try_parse_duration(right)
        return (float(left), float(parsed)) if parsed is not None else None
    if isinstance(right, Duration) and isinstance(left, str):
        parsed = try_parse_duration(left)
        return (float(parsed), float(right)) if parsed is not None else None
    if isinstance(left, ByteSize) and isinstance(right, str):
        parsed_sz = try_parse_size(right)
        return (int(left), int(parsed_sz)) if parsed_sz is not None else None
    if isinstance(right, ByteSize) and isinstance(left, str):
        parsed_sz = try_parse_size(left)
        return (int(parsed_sz), int(right)) if parsed_sz is not None else None
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left), float(right)
    if isinstance(left, (int, float)) and isinstance(right, str):
        num = coerce_number(right)
        return (float(left), num) if num is not None else None
    if isinstance(right, (int, float)) and isinstance(left, str):
        num = coerce_number(left)
        return (num, float(right)) if num is not None else None
    if isinstance(left, str) and isinstance(right, str):
        return left, right
    return None


def _compare_values(op: str, left: Any, right: Any) -> bool:
    if op == "==":
        return _strict_eq(left, right)
    if op == "!=":
        return not _strict_eq(left, right)

    if op in {"~=", "!~"}:
        if left is None:
            matched = False
        else:
            pat = right if isinstance(right, re.Pattern) else _compile_regex(str(right))
            matched = pat.search(str(left)) is not None
        return matched if op == "~=" else not matched

    if op in {"in", "not in"}:
        if isinstance(right, (list, tuple, set, frozenset)):
            found = any(_strict_eq(left, item) for item in right)
        elif isinstance(right, str):
            found = left is not None and str(left) in right
        else:
            found = False
        return found if op == "in" else not found

    if op == "contains":
        if left is None:
            return False
        if isinstance(left, (list, tuple, set, frozenset)):
            return any(_strict_eq(item, right) for item in left)
        return right is not None and str(right) in str(left)

    if op == "startswith":
        if left is None or right is None:
            return False
        return str(left).startswith(str(right))

    if op == "endswith":
        if left is None or right is None:
            return False
        return str(left).endswith(str(right))

    pair = _normalize_for_order(left, right)
    if pair is None:
        return False
    a, b = pair
    if op == "<":
        return bool(a < b)
    if op == "<=":
        return bool(a <= b)
    if op == ">":
        return bool(a > b)
    if op == ">=":
        return bool(a >= b)
    raise EvaluationError(f"unsupported comparison operator {op!r}")


def _call_builtin(name: str, raw_args: tuple[Expr, ...], record: LogRecord) -> Any:
    if name == "exists":
        if len(raw_args) != 1:
            raise EvaluationError("exists() takes exactly 1 argument")
        arg = raw_args[0]
        if isinstance(arg, FieldExpr):
            if arg.path in {"_raw", "_line", "_source", "_ts"}:
                return eval_expr(arg, record) is not None
            found, val = resolve_path(record.fields, arg.path)
            return found and val is not None
        return eval_expr(arg, record) is not None

    if name == "coalesce":
        for arg in raw_args:
            val = eval_expr(arg, record)
            if val is not None:
                return val
        return None

    args = [eval_expr(arg, record) for arg in raw_args]

    if name == "lower":
        if len(args) != 1:
            raise EvaluationError("lower() takes 1 argument")
        return None if args[0] is None else str(args[0]).lower()
    if name == "upper":
        if len(args) != 1:
            raise EvaluationError("upper() takes 1 argument")
        return None if args[0] is None else str(args[0]).upper()
    if name == "trim":
        if len(args) != 1:
            raise EvaluationError("trim() takes 1 argument")
        return None if args[0] is None else str(args[0]).strip()
    if name == "len":
        if len(args) != 1:
            raise EvaluationError("len() takes 1 argument")
        val = args[0]
        if val is None:
            return 0
        if isinstance(val, (str, list, tuple, dict, set)):
            return len(val)
        return len(str(val))
    if name == "abs":
        if len(args) != 1:
            raise EvaluationError("abs() takes 1 argument")
        num = coerce_number(args[0])
        return abs(num) if num is not None else None
    if name == "round":
        if len(args) not in {1, 2}:
            raise EvaluationError("round() takes 1 or 2 arguments")
        num = coerce_number(args[0])
        if num is None:
            return None
        digits = int(args[1]) if len(args) == 2 and args[1] is not None else 0
        return round(num, digits)
    if name == "int":
        if len(args) != 1:
            raise EvaluationError("int() takes 1 argument")
        num = coerce_number(args[0])
        return int(num) if num is not None else None
    if name == "float":
        if len(args) != 1:
            raise EvaluationError("float() takes 1 argument")
        return coerce_number(args[0])
    if name == "str":
        if len(args) != 1:
            raise EvaluationError("str() takes 1 argument")
        return None if args[0] is None else str(args[0])
    if name == "substr":
        if len(args) not in {2, 3}:
            raise EvaluationError("substr() takes 2 or 3 arguments: substr(s, start[, length])")
        if args[0] is None:
            return None
        text = str(args[0])
        start = int(args[1])
        if len(args) == 2:
            return text[start:]
        length = max(0, int(args[2]))
        return text[start : start + length]
    if name == "split":
        if len(args) not in {2, 3}:
            raise EvaluationError("split() takes 2 or 3 arguments: split(s, sep[, idx])")
        if args[0] is None:
            return None
        parts = str(args[0]).split(str(args[1]))
        if len(args) == 3:
            idx = int(args[2])
            return parts[idx] if -len(parts) <= idx < len(parts) else None
        return parts
    if name == "replace":
        if len(args) != 3:
            raise EvaluationError("replace() takes 3 arguments: replace(s, old, new)")
        if args[0] is None:
            return None
        return str(args[0]).replace(str(args[1]), str(args[2]))
    if name == "contains":
        if len(args) != 2:
            raise EvaluationError("contains() takes 2 arguments")
        return _compare_values("contains", args[0], args[1])

    raise EvaluationError(f"unknown function {name!r}")


def eval_expr(expr: Expr, record: LogRecord) -> Any:
    """Evaluate an expression AST node against a single LogRecord."""
    if isinstance(expr, LiteralExpr):
        return expr.value
    if isinstance(expr, RegexExpr):
        return expr.pattern
    if isinstance(expr, ListExpr):
        return [eval_expr(item, record) for item in expr.items]
    if isinstance(expr, FieldExpr):
        found, val = resolve_path(record.fields, expr.path)
        if found:
            return val
        if expr.path == "_raw":
            return record.raw
        if expr.path == "_line":
            return record.line_no
        if expr.path == "_source":
            return record.source
        if expr.path == "_ts":
            return record.timestamp
        return None
    if isinstance(expr, UnaryExpr):
        val = eval_expr(expr.operand, record)
        if expr.op == "not":
            return not bool(val)
        if expr.op == "-":
            num = coerce_number(val)
            return -num if num is not None else None
        raise EvaluationError(f"unknown unary operator {expr.op!r}")
    if isinstance(expr, BinaryExpr):
        if expr.op == "and":
            return bool(eval_expr(expr.left, record)) and bool(eval_expr(expr.right, record))
        if expr.op == "or":
            return bool(eval_expr(expr.left, record)) or bool(eval_expr(expr.right, record))

        left = eval_expr(expr.left, record)
        right = eval_expr(expr.right, record)

        if expr.op in {"+", "-", "*", "/", "%"}:
            if expr.op == "+" and (isinstance(left, str) or isinstance(right, str)):
                if left is None or right is None:
                    return None
                return f"{left}{right}"
            a = coerce_number(left)
            b = coerce_number(right)
            if a is None or b is None:
                return None
            if expr.op == "+":
                return a + b
            if expr.op == "-":
                return a - b
            if expr.op == "*":
                return a * b
            if expr.op == "/":
                return a / b if b != 0 else None
            if expr.op == "%":
                return a % b if b != 0 else None

        return _compare_values(expr.op, left, right)
    if isinstance(expr, CallExpr):
        return _call_builtin(expr.name, expr.args, record)

    raise EvaluationError(f"unsupported expression node {type(expr).__name__}")


def _sort_key_tuple(value: Any) -> tuple[int, int, Any]:
    if value is None:
        return (2, 0, "")
    if isinstance(value, bool):
        return (0, 0, int(value))
    if isinstance(value, (int, float)):
        return (0, 1, float(value))
    return (0, 2, str(value))


def _execute_stage(records: Iterable[LogRecord], stage: Stage) -> Iterator[LogRecord]:
    if isinstance(stage, WhereStage):
        for rec in records:
            if bool(eval_expr(stage.predicate, rec)):
                yield rec
        return

    if isinstance(stage, EvalStage):
        for rec in records:
            cloned = rec.clone()
            for assign in stage.assignments:
                val = eval_expr(assign.expr, cloned)
                set_path(cloned.fields, assign.target, val)
            yield cloned
        return

    if isinstance(stage, SelectStage):
        for rec in records:
            projected: dict[str, Any] = {}
            for fld in stage.fields:
                found, val = resolve_path(rec.fields, fld.path)
                if not found:
                    if fld.path == "_raw":
                        val = rec.raw
                    elif fld.path == "_line":
                        val = rec.line_no
                    elif fld.path == "_source":
                        val = rec.source
                    elif fld.path == "_ts":
                        val = rec.timestamp
                out_name = fld.alias or fld.path
                projected[out_name] = val
            yield LogRecord(
                fields=projected,
                raw=rec.raw,
                timestamp=rec.timestamp,
                line_no=rec.line_no,
                source=rec.source,
            )
        return

    if isinstance(stage, ExcludeStage):
        drop = set(stage.fields)
        for rec in records:
            remaining = {k: v for k, v in rec.fields.items() if k not in drop}
            yield LogRecord(
                fields=remaining,
                raw=rec.raw,
                timestamp=rec.timestamp,
                line_no=rec.line_no,
                source=rec.source,
            )
        return

    if isinstance(stage, DedupStage):
        seen: set[tuple[Any, ...]] = set()
        for rec in records:
            parts: list[Any] = []
            for fld in stage.fields:
                _, val = resolve_path(rec.fields, fld)
                parts.append(val if isinstance(val, (str, int, float, bool, type(None))) else str(val))
            key = tuple(parts)
            if key not in seen:
                seen.add(key)
                yield rec
        return

    if isinstance(stage, LimitStage):
        if stage.from_tail:
            yield from deque(records, maxlen=stage.count)
            return
        if stage.count == 0:
            return
        emitted = 0
        for rec in records:
            yield rec
            emitted += 1
            if emitted >= stage.count:
                return
        return

    if isinstance(stage, (StatsStage, TimechartStage)):
        span = stage.span_seconds if isinstance(stage, TimechartStage) else None
        group = AggregatorGroup(
            specs=list(stage.aggs),
            group_by=list(stage.group_by),
            span_seconds=span,
        )
        for rec in records:
            group.add(resolve_path, rec)
        for idx, row in enumerate(group.rows(), start=1):
            yield LogRecord(fields=row, line_no=idx, source="<stats>")
        return

    if isinstance(stage, TopStage):
        counts: Counter[tuple[Any, ...]] = Counter()
        total = 0
        for rec in records:
            total += 1
            parts: list[Any] = []
            for fld in stage.fields:
                _, val = resolve_path(rec.fields, fld)
                parts.append(val if isinstance(val, (str, int, float, bool, type(None))) else str(val))
            counts[tuple(parts)] += 1
        for idx, (key, cnt) in enumerate(counts.most_common(stage.limit), start=1):
            row: dict[str, Any] = {}
            for fld, val in zip(stage.fields, key):
                row[fld] = val
            row["count"] = cnt
            row["percent"] = round((100.0 * cnt / total) if total else 0.0, 2)
            yield LogRecord(fields=row, line_no=idx, source="<top>")
        return

    if isinstance(stage, ClusterStage):
        miner = DrainMiner(depth=stage.depth, sim_threshold=stage.sim_threshold)
        for rec in records:
            found, val = resolve_path(rec.fields, stage.field)
            if found and val is not None:
                text = str(val)
            else:
                text = rec.raw
            miner.add_message(text)
        total = miner.total_messages
        for idx, cluster in enumerate(miner.clusters(), start=1):
            row = {
                "cluster_id": cluster.cluster_id,
                "count": cluster.count,
                "percent": round((100.0 * cluster.count / total) if total else 0.0, 2),
                "template": cluster.template,
                "sample": cluster.sample_raw,
            }
            yield LogRecord(fields=row, line_no=idx, source="<cluster>")
        return

    if isinstance(stage, SortStage):
        items = list(records)
        for sort_key in reversed(stage.keys):
            if sort_key.descending:
                # Keep missing/null values at the tail even on descending sort.
                non_null = [r for r in items if resolve_path(r.fields, sort_key.field)[1] is not None]
                nulls = [r for r in items if resolve_path(r.fields, sort_key.field)[1] is None]
                non_null.sort(
                    key=lambda r: _sort_key_tuple(resolve_path(r.fields, sort_key.field)[1]),
                    reverse=True,
                )
                items = non_null + nulls
            else:
                items.sort(
                    key=lambda r: _sort_key_tuple(resolve_path(r.fields, sort_key.field)[1]),
                )
        yield from items
        return

    raise EvaluationError(f"unsupported stage {type(stage).__name__}")


def run_pipeline(records: Iterable[LogRecord], plan: QueryPlan) -> Iterator[LogRecord]:
    """Execute a compiled QueryPlan lazily over an iterable of LogRecords."""
    stream: Iterable[LogRecord] = records
    for stage in plan.stages:
        stream = _execute_stage(stream, stage)
    yield from stream


def stream_query(
    lines: Iterable[str],
    query_str: str = "",
    *,
    fmt: str = "auto",
    source: str = "<stream>",
    strict: bool = False,
) -> Iterator[LogRecord]:
    """Parse raw log lines and execute a DSL query lazily."""
    plan = parse_query(query_str)
    detector = FormatDetector()
    records = detector.parse_stream(lines, fmt=fmt, source=source, strict=strict)
    yield from run_pipeline(records, plan)


def query(
    lines: Iterable[str],
    query_str: str = "",
    *,
    fmt: str = "auto",
    source: str = "<stream>",
    strict: bool = False,
) -> list[LogRecord]:
    """Execute a DSL query over an iterable of lines and return a list of LogRecords."""
    return list(stream_query(lines, query_str, fmt=fmt, source=source, strict=strict))


def _open_input_handle(path_str: str, stack: ExitStack) -> tuple[str, TextIO]:
    if path_str == "-":
        return "<stdin>", sys.stdin
    path = Path(path_str)
    if path.suffix.lower() == ".gz":
        fh = stack.enter_context(gzip.open(path, "rt", encoding="utf-8", errors="replace"))
        return str(path), fh
    fh = stack.enter_context(open(path, "rt", encoding="utf-8", errors="replace"))
    return str(path), fh


def stream_files(
    paths: Sequence[str],
    query_str: str = "",
    *,
    fmt: str = "auto",
    strict: bool = False,
) -> Iterator[LogRecord]:
    """Stream and query one or more log files (including .gz and '-' stdin)."""
    plan = parse_query(query_str)
    detector = FormatDetector()

    def _combined_records() -> Iterator[LogRecord]:
        target_paths = list(paths) if paths else ["-"]
        with ExitStack() as stack:
            for p in target_paths:
                source_name, handle = _open_input_handle(p, stack)
                yield from detector.parse_stream(
                    handle,
                    fmt=fmt,
                    source=source_name,
                    strict=strict,
                )

    yield from run_pipeline(_combined_records(), plan)
