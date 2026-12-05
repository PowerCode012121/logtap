"""Lexer and recursive-descent parser for the logtap pipeline query DSL."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from logtap.errors import QuerySyntaxError
from logtap.stats import AggSpec
from logtap.types import parse_duration, parse_size


@dataclass(frozen=True, slots=True)
class Token:
    kind: str
    value: Any
    pos: int


# ---- Expression AST ----

class Expr:
    """Base expression node."""

    def describe(self) -> str:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class LiteralExpr(Expr):
    value: Any

    def describe(self) -> str:
        return repr(self.value)


@dataclass(frozen=True, slots=True)
class RegexExpr(Expr):
    pattern: re.Pattern[str]

    def describe(self) -> str:
        return f"/{self.pattern.pattern}/"


@dataclass(frozen=True, slots=True)
class ListExpr(Expr):
    items: tuple[Expr, ...]

    def describe(self) -> str:
        return "[" + ", ".join(item.describe() for item in self.items) + "]"


@dataclass(frozen=True, slots=True)
class FieldExpr(Expr):
    path: str

    def describe(self) -> str:
        return self.path


@dataclass(frozen=True, slots=True)
class UnaryExpr(Expr):
    op: str
    operand: Expr

    def describe(self) -> str:
        return f"({self.op} {self.operand.describe()})"


@dataclass(frozen=True, slots=True)
class BinaryExpr(Expr):
    op: str
    left: Expr
    right: Expr

    def describe(self) -> str:
        return f"({self.left.describe()} {self.op} {self.right.describe()})"


@dataclass(frozen=True, slots=True)
class CallExpr(Expr):
    name: str
    args: tuple[Expr, ...]

    def describe(self) -> str:
        return f"{self.name}({', '.join(a.describe() for a in self.args)})"


# ---- Pipeline Stage AST ----

class Stage:
    """Base pipeline stage node."""

    def describe(self) -> str:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class WhereStage(Stage):
    predicate: Expr

    def describe(self) -> str:
        return f"Where({self.predicate.describe()})"


@dataclass(frozen=True, slots=True)
class EvalAssignment:
    target: str
    expr: Expr


@dataclass(frozen=True, slots=True)
class EvalStage(Stage):
    assignments: tuple[EvalAssignment, ...]

    def describe(self) -> str:
        parts = [f"{a.target} = {a.expr.describe()}" for a in self.assignments]
        return f"Eval({', '.join(parts)})"


@dataclass(frozen=True, slots=True)
class SelectField:
    path: str
    alias: str | None = None


@dataclass(frozen=True, slots=True)
class SelectStage(Stage):
    fields: tuple[SelectField, ...]

    def describe(self) -> str:
        parts = [
            f"{f.path} as {f.alias}" if f.alias else f.path
            for f in self.fields
        ]
        return f"Select({', '.join(parts)})"


@dataclass(frozen=True, slots=True)
class ExcludeStage(Stage):
    fields: tuple[str, ...]

    def describe(self) -> str:
        return f"Exclude({', '.join(self.fields)})"


def _describe_agg(a: AggSpec) -> str:
    if a.func == "pct" and a.param is not None:
        return f"pct({a.field}, {a.param:g}) as {a.alias}"
    return f"{a.func}({a.field or ''}) as {a.alias}"


@dataclass(frozen=True, slots=True)
class StatsStage(Stage):
    aggs: tuple[AggSpec, ...]
    group_by: tuple[str, ...]

    def describe(self) -> str:
        aggs_str = ", ".join(_describe_agg(a) for a in self.aggs)
        if self.group_by:
            return f"Stats({aggs_str} BY {', '.join(self.group_by)})"
        return f"Stats({aggs_str})"


@dataclass(frozen=True, slots=True)
class TimechartStage(Stage):
    span_seconds: float
    aggs: tuple[AggSpec, ...]
    group_by: tuple[str, ...]

    def describe(self) -> str:
        aggs_str = ", ".join(_describe_agg(a) for a in self.aggs)
        by_str = f" BY {', '.join(self.group_by)}" if self.group_by else ""
        return f"Timechart(span={self.span_seconds}s; {aggs_str}{by_str})"


@dataclass(frozen=True, slots=True)
class TopStage(Stage):
    fields: tuple[str, ...]
    limit: int = 10

    def describe(self) -> str:
        return f"Top(n={self.limit}, fields={', '.join(self.fields)})"


@dataclass(frozen=True, slots=True)
class ClusterStage(Stage):
    field: str = "message"
    depth: int = 4
    sim_threshold: float = 0.4

    def describe(self) -> str:
        return f"Cluster(field={self.field}, depth={self.depth}, sim={self.sim_threshold})"


@dataclass(frozen=True, slots=True)
class SortKey:
    field: str
    descending: bool = False


@dataclass(frozen=True, slots=True)
class SortStage(Stage):
    keys: tuple[SortKey, ...]

    def describe(self) -> str:
        parts = [f"-{k.field}" if k.descending else k.field for k in self.keys]
        return f"Sort({', '.join(parts)})"


@dataclass(frozen=True, slots=True)
class DedupStage(Stage):
    fields: tuple[str, ...]

    def describe(self) -> str:
        return f"Dedup({', '.join(self.fields)})"


@dataclass(frozen=True, slots=True)
class LimitStage(Stage):
    count: int
    from_tail: bool = False

    def describe(self) -> str:
        kind = "Tail" if self.from_tail else "Limit"
        return f"{kind}({self.count})"


@dataclass(frozen=True, slots=True)
class QueryPlan:
    raw_query: str
    stages: tuple[Stage, ...]

    def explain(self) -> str:
        if not self.stages:
            return "Pipeline: <passthrough>"
        lines = ["Pipeline:"]
        for idx, stage in enumerate(self.stages, start=1):
            lines.append(f"  {idx}. {stage.describe()}")
        return "\n".join(lines)


_KEYWORDS = frozenset({"and", "or", "not", "in", "contains", "startswith", "endswith", "as", "by"})
_STAGE_NAMES = frozenset({
    "where",
    "eval",
    "select",
    "fields",
    "exclude",
    "stats",
    "timechart",
    "top",
    "cluster",
    "sort",
    "dedup",
    "limit",
    "head",
    "tail",
})

_FILTER_DISAMBIGUATION_OPS = frozenset({
    "==", "!=", "~=", "~", "!~", "<", "<=", ">", ">=",
    "and", "or", "in", "contains", "startswith", "endswith",
})

_UNIT_NUM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(ns|us|µs|ms|kib|mib|gib|tib|kb|mb|gb|tb|s|m|h|d|b)\b",
    re.IGNORECASE,
)


def tokenize(query: str) -> list[Token]:
    """Convert a query DSL string into a token stream."""
    tokens: list[Token] = []
    n = len(query)
    i = 0

    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue

        # Multi-char operators
        two = query[i : i + 2]
        if two in {"==", "!=", "<=", ">=", "~=", "!~"}:
            tokens.append(Token("OP", two, i))
            i += 2
            continue

        if ch in {"|", "(", ")", "[", "]", ",", "="}:
            tokens.append(Token(ch, ch, i))
            i += 1
            continue

        if ch in {"<", ">", "+", "-", "*", "%", "~"}:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue

        if ch == "/":
            # Disambiguate regex literal vs division operator.
            prev_kind = tokens[-1].kind if tokens else ""
            prev_val = tokens[-1].value if tokens else ""
            is_regex_ctx = (
                not tokens
                or prev_kind in {"(", "[", ",", "=", "|"}
                or (prev_kind == "OP")
                or (prev_kind == "KW" and prev_val in {"and", "or", "not"})
                or (prev_kind == "IDENT" and prev_val in _STAGE_NAMES)
            )
            if is_regex_ctx:
                start = i
                i += 1
                buf: list[str] = []
                closed = False
                while i < n:
                    cur = query[i]
                    if cur == "\\" and i + 1 < n:
                        nxt = query[i + 1]
                        if nxt == "/":
                            buf.append("/")
                        else:
                            buf.append(cur)
                            buf.append(nxt)
                        i += 2
                        continue
                    if cur == "/":
                        closed = True
                        i += 1
                        break
                    buf.append(cur)
                    i += 1
                if not closed:
                    raise QuerySyntaxError("unterminated regex literal", query=query, pos=start)
                flags = 0
                while i < n and query[i].isalpha():
                    fl = query[i].lower()
                    if fl == "i":
                        flags |= re.IGNORECASE
                    elif fl == "m":
                        flags |= re.MULTILINE
                    elif fl == "s":
                        flags |= re.DOTALL
                    else:
                        raise QuerySyntaxError(f"unsupported regex flag {query[i]!r}", query=query, pos=i)
                    i += 1
                pattern_str = "".join(buf)
                try:
                    compiled = re.compile(pattern_str, flags)
                except re.error as exc:
                    raise QuerySyntaxError(f"invalid regex /{pattern_str}/: {exc}", query=query, pos=start) from exc
                tokens.append(Token("REGEX", compiled, start))
                continue
            tokens.append(Token("OP", "/", i))
            i += 1
            continue

        if ch in {'"', "'"}:
            quote = ch
            start = i
            i += 1
            buf = []
            closed = False
            while i < n:
                cur = query[i]
                if cur == "\\" and i + 1 < n:
                    nxt = query[i + 1]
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
                if cur == quote:
                    closed = True
                    i += 1
                    break
                buf.append(cur)
                i += 1
            if not closed:
                raise QuerySyntaxError("unterminated string literal", query=query, pos=start)
            tokens.append(Token("STR", "".join(buf), start))
            continue

        if ch.isdigit():
            start = i
            unit_match = _UNIT_NUM_RE.match(query, i)
            if unit_match:
                raw_unit = unit_match.group(0)
                unit_suffix = unit_match.group(2).lower()
                i = unit_match.end()
                if unit_suffix in {"ns", "us", "µs", "ms", "s", "m", "h", "d"}:
                    tokens.append(Token("DUR", parse_duration(raw_unit), start))
                else:
                    tokens.append(Token("SIZE", parse_size(raw_unit), start))
                continue

            has_dot = False
            while i < n and (query[i].isdigit() or (query[i] == "." and not has_dot)):
                if query[i] == ".":
                    has_dot = True
                i += 1
            num_str = query[start:i]
            val: int | float = float(num_str) if has_dot else int(num_str)
            tokens.append(Token("NUM", val, start))
            continue

        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (query[i].isalnum() or query[i] in {"_", "."}):
                i += 1
            ident = query[start:i]
            # Parse bracket indexing chained onto field paths, e.g. items[0].id
            while i < n and query[i] == "[":
                br_start = i
                i += 1
                while i < n and query[i].isdigit():
                    i += 1
                if i >= n or query[i] != "]":
                    raise QuerySyntaxError("invalid array index in field path", query=query, pos=br_start)
                i += 1
                while i < n and (query[i].isalnum() or query[i] in {"_", "."}):
                    i += 1
                ident = query[start:i]

            lower = ident.lower()
            if lower == "true":
                tokens.append(Token("BOOL", True, start))
            elif lower == "false":
                tokens.append(Token("BOOL", False, start))
            elif lower == "null":
                tokens.append(Token("NULL", None, start))
            elif lower in _KEYWORDS:
                tokens.append(Token("KW", lower, start))
            else:
                tokens.append(Token("IDENT", ident, start))
            continue

        raise QuerySyntaxError(f"unexpected character {ch!r}", query=query, pos=i)

    tokens.append(Token("EOF", None, n))
    return tokens


class _Parser:
    def __init__(self, tokens: list[Token], query: str) -> None:
        self.tokens = tokens
        self.query = query
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def match(self, kind: str, value: Any = None) -> Token | None:
        tok = self.peek()
        if tok.kind != kind:
            return None
        if value is not None and tok.value != value:
            return None
        self.pos += 1
        return tok

    def expect(self, kind: str, value: Any = None, msg: str | None = None) -> Token:
        tok = self.peek()
        if tok.kind != kind or (value is not None and tok.value != value):
            detail = msg or f"expected {value or kind}, got {tok.value or tok.kind}"
            raise QuerySyntaxError(detail, query=self.query, pos=tok.pos)
        self.pos += 1
        return tok

    def parse_pipeline(self) -> QueryPlan:
        if self.peek().kind == "EOF":
            return QueryPlan(raw_query=self.query, stages=())

        stages: list[Stage] = []
        if self.match("|"):
            pass

        first = self.peek()
        if first.kind == "IDENT" and first.value.lower() in _STAGE_NAMES:
            nxt = self.peek(1)
            is_filter_expr = (
                (nxt.kind in {"OP", "KW"} and nxt.value in _FILTER_DISAMBIGUATION_OPS)
                or (
                    nxt.kind == "KW"
                    and nxt.value == "not"
                    and self.peek(2).kind == "KW"
                    and self.peek(2).value == "in"
                )
            )
            if first.value.lower() == "where" or not is_filter_expr:
                stages.append(self._parse_stage())
            else:
                stages.append(WhereStage(self.parse_expr()))
        elif first.kind != "EOF":
            stages.append(WhereStage(self.parse_expr()))

        while self.match("|"):
            if self.peek().kind == "EOF":
                raise QuerySyntaxError("expected stage after '|'", query=self.query, pos=self.peek().pos)
            stages.append(self._parse_stage())

        if self.peek().kind != "EOF":
            tok = self.peek()
            raise QuerySyntaxError(
                f"unexpected token {tok.value!r} (use '|' between pipeline stages)",
                query=self.query,
                pos=tok.pos,
            )

        return QueryPlan(raw_query=self.query, stages=tuple(stages))

    def _parse_stage(self) -> Stage:
        tok = self.expect("IDENT", msg="expected pipeline stage name")
        name = tok.value.lower()
        if name == "where":
            return WhereStage(self.parse_expr())
        if name == "eval":
            return self._parse_eval()
        if name in {"select", "fields"}:
            return self._parse_select()
        if name == "exclude":
            return self._parse_exclude()
        if name == "stats":
            return self._parse_stats()
        if name == "timechart":
            return self._parse_timechart()
        if name == "top":
            return self._parse_top()
        if name == "cluster":
            return self._parse_cluster()
        if name == "sort":
            return self._parse_sort()
        if name == "dedup":
            return self._parse_dedup()
        if name in {"limit", "head", "tail"}:
            return self._parse_limit(from_tail=(name == "tail"))
        raise QuerySyntaxError(f"unknown pipeline stage {tok.value!r}", query=self.query, pos=tok.pos)

    def _at_stage_end(self) -> bool:
        return self.peek().kind in {"|", "EOF"}

    def _parse_eval(self) -> EvalStage:
        assignments: list[EvalAssignment] = []
        while True:
            target = self.expect("IDENT", msg="expected target field name").value
            self.expect("=", msg="expected '=' in eval assignment")
            expr = self.parse_expr()
            assignments.append(EvalAssignment(target=target, expr=expr))
            if not self.match(","):
                break
        return EvalStage(tuple(assignments))

    def _parse_select(self) -> SelectStage:
        fields: list[SelectField] = []
        while True:
            path = self.expect("IDENT", msg="expected field name").value
            alias: str | None = None
            if self.match("KW", "as"):
                alias = self.expect("IDENT", msg="expected alias after 'as'").value
            fields.append(SelectField(path=path, alias=alias))
            if not self.match(","):
                break
        return SelectStage(tuple(fields))

    def _parse_exclude(self) -> ExcludeStage:
        fields: list[str] = []
        while True:
            fields.append(self.expect("IDENT", msg="expected field name").value)
            if not self.match(","):
                break
        return ExcludeStage(tuple(fields))

    def _parse_agg_spec(self) -> AggSpec:
        fn_tok = self.expect("IDENT", msg="expected aggregation function (e.g. count, avg, p95)")
        fn = fn_tok.value.lower()
        self.expect("(", msg="expected '(' after aggregation function")

        fld: str | None = None
        param: float | None = None
        norm_fn = fn

        if not self.match(")"):
            fld = self.expect("IDENT", msg="expected field name inside aggregation").value
            if fn == "pct":
                self.expect(",", msg="expected percentile value in pct(field, q)")
                q_tok = self.expect("NUM", msg="expected numeric percentile in (0, 100)")
                q_val = float(q_tok.value)
                param = q_val / 100.0 if q_val > 1.0 else q_val
            self.expect(")", msg="expected ')' after aggregation arguments")

        if fn in {"p50", "p75", "p90", "p95", "p99"}:
            norm_fn = "pct"
            param = int(fn[1:]) / 100.0
        elif fn.startswith("p") and fn[1:].isdigit():
            pct_val = int(fn[1:])
            if not 1 <= pct_val <= 99:
                raise QuerySyntaxError(f"invalid percentile {fn!r}", query=self.query, pos=fn_tok.pos)
            norm_fn = "pct"
            param = pct_val / 100.0

        if norm_fn != "count" and fld is None:
            raise QuerySyntaxError(f"aggregation {fn}() requires a field argument", query=self.query, pos=fn_tok.pos)
        if norm_fn == "pct" and (param is None or not 0.0 < param < 1.0):
            raise QuerySyntaxError("percentile must be strictly between 0 and 100", query=self.query, pos=fn_tok.pos)
        if norm_fn not in {"count", "dc", "distinct", "sum", "avg", "mean", "min", "max", "stdev", "pct"}:
            raise QuerySyntaxError(f"unknown aggregation {fn!r}", query=self.query, pos=fn_tok.pos)

        alias: str
        if self.match("KW", "as"):
            alias = self.expect("IDENT", msg="expected alias after 'as'").value
        else:
            if fld is None:
                alias = fn
            else:
                safe_fld = fld.replace(".", "_")
                alias = f"{fn}_{safe_fld}"

        return AggSpec(func=norm_fn, field=fld, alias=alias, param=param)

    def _parse_stats(self) -> StatsStage:
        aggs: list[AggSpec] = []
        while True:
            aggs.append(self._parse_agg_spec())
            if not self.match(","):
                break
        group_by: list[str] = []
        if self.match("KW", "by"):
            while True:
                group_by.append(self.expect("IDENT", msg="expected group-by field").value)
                if not self.match(","):
                    break
        return StatsStage(aggs=tuple(aggs), group_by=tuple(group_by))

    def _parse_timechart(self) -> TimechartStage:
        span_tok = self.peek()
        if span_tok.kind == "DUR":
            self.advance()
            span_seconds = float(span_tok.value)
        elif span_tok.kind == "NUM":
            self.advance()
            span_seconds = float(span_tok.value)
        else:
            raise QuerySyntaxError(
                "timechart requires a span duration (e.g. 1m, 5m, 1h)",
                query=self.query,
                pos=span_tok.pos,
            )
        if span_seconds <= 0:
            raise QuerySyntaxError("timechart span must be positive", query=self.query, pos=span_tok.pos)

        aggs: list[AggSpec] = []
        while True:
            aggs.append(self._parse_agg_spec())
            if not self.match(","):
                break
        group_by: list[str] = []
        if self.match("KW", "by"):
            while True:
                group_by.append(self.expect("IDENT", msg="expected group-by field").value)
                if not self.match(","):
                    break
        return TimechartStage(span_seconds=span_seconds, aggs=tuple(aggs), group_by=tuple(group_by))

    def _parse_top(self) -> TopStage:
        limit = 10
        if self.peek().kind == "NUM":
            num = self.advance().value
            limit = int(num)
        fields: list[str] = []
        while True:
            fields.append(self.expect("IDENT", msg="expected field name for top").value)
            if not self.match(","):
                break
        return TopStage(fields=tuple(fields), limit=max(1, limit))

    def _parse_cluster(self) -> ClusterStage:
        fld = "message"
        depth = 4
        sim = 0.4
        while not self._at_stage_end():
            tok = self.expect("IDENT", msg="expected cluster field or option (field=, depth=, sim=)")
            if self.match("="):
                opt = tok.value.lower()
                if opt == "field":
                    fld = self.expect("IDENT", msg="expected field name").value
                elif opt == "depth":
                    depth = int(self.expect("NUM", msg="expected integer depth").value)
                elif opt == "sim":
                    sim = float(self.expect("NUM", msg="expected float similarity in (0, 1]").value)
                else:
                    raise QuerySyntaxError(f"unknown cluster option {tok.value!r}", query=self.query, pos=tok.pos)
            else:
                fld = tok.value
        return ClusterStage(field=fld, depth=depth, sim_threshold=sim)

    def _parse_sort(self) -> SortStage:
        keys: list[SortKey] = []
        while True:
            desc = False
            if self.match("OP", "-"):
                desc = True
            elif self.match("OP", "+"):
                desc = False
            fld = self.expect("IDENT", msg="expected sort field").value
            keys.append(SortKey(field=fld, descending=desc))
            if not self.match(","):
                break
        return SortStage(tuple(keys))

    def _parse_dedup(self) -> DedupStage:
        fields: list[str] = []
        while True:
            fields.append(self.expect("IDENT", msg="expected field name for dedup").value)
            if not self.match(","):
                break
        return DedupStage(tuple(fields))

    def _parse_limit(self, *, from_tail: bool) -> LimitStage:
        num_tok = self.expect("NUM", msg="expected positive integer count")
        count = int(num_tok.value)
        if count < 0:
            raise QuerySyntaxError("limit count cannot be negative", query=self.query, pos=num_tok.pos)
        return LimitStage(count=count, from_tail=from_tail)

    # ---- Expression Parsing ----

    def parse_expr(self) -> Expr:
        return self._parse_or()

    def _parse_or(self) -> Expr:
        node = self._parse_and()
        while self.match("KW", "or"):
            right = self._parse_and()
            node = BinaryExpr("or", node, right)
        return node

    def _parse_and(self) -> Expr:
        node = self._parse_not()
        while self.match("KW", "and"):
            right = self._parse_not()
            node = BinaryExpr("and", node, right)
        return node

    def _parse_not(self) -> Expr:
        if self.match("KW", "not"):
            return UnaryExpr("not", self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> Expr:
        left = self._parse_additive()
        tok = self.peek()

        if tok.kind == "OP" and tok.value in {"==", "!=", "<", "<=", ">", ">=", "~=", "~", "!~"}:
            op = self.advance().value
            if op == "~":
                op = "~="
            right = self._parse_additive()
            return BinaryExpr(op, left, right)

        if tok.kind == "KW" and tok.value in {"in", "contains", "startswith", "endswith"}:
            op = self.advance().value
            right = self._parse_additive()
            return BinaryExpr(op, left, right)

        if tok.kind == "KW" and tok.value == "not" and self.peek(1).kind == "KW" and self.peek(1).value == "in":
            self.advance()
            self.advance()
            right = self._parse_additive()
            return BinaryExpr("not in", left, right)

        return left

    def _parse_additive(self) -> Expr:
        node = self._parse_multiplicative()
        while self.peek().kind == "OP" and self.peek().value in {"+", "-"}:
            op = self.advance().value
            right = self._parse_multiplicative()
            node = BinaryExpr(op, node, right)
        return node

    def _parse_multiplicative(self) -> Expr:
        node = self._parse_unary()
        while self.peek().kind == "OP" and self.peek().value in {"*", "/", "%"}:
            op = self.advance().value
            right = self._parse_unary()
            node = BinaryExpr(op, node, right)
        return node

    def _parse_unary(self) -> Expr:
        if self.match("OP", "-"):
            return UnaryExpr("-", self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> Expr:
        tok = self.peek()

        if tok.kind in {"STR", "NUM", "BOOL", "NULL", "DUR", "SIZE"}:
            self.advance()
            return LiteralExpr(tok.value)

        if tok.kind == "REGEX":
            self.advance()
            return RegexExpr(tok.value)

        if self.match("("):
            expr = self.parse_expr()
            self.expect(")", msg="expected ')'")
            return expr

        if self.match("["):
            items: list[Expr] = []
            if not self.match("]"):
                while True:
                    items.append(self.parse_expr())
                    if not self.match(","):
                        break
                self.expect("]", msg="expected ']'")
            return ListExpr(tuple(items))

        if tok.kind == "IDENT":
            self.advance()
            if self.match("("):
                args: list[Expr] = []
                if not self.match(")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.match(","):
                            break
                    self.expect(")", msg="expected ')' after function arguments")
                return CallExpr(tok.value.lower(), tuple(args))
            return FieldExpr(tok.value)

        raise QuerySyntaxError(
            f"unexpected token {tok.value or tok.kind!r} in expression",
            query=self.query,
            pos=tok.pos,
        )


def parse_query(query: str) -> QueryPlan:
    """Parse a pipeline query string into a validated QueryPlan AST."""
    tokens = tokenize(query)
    return _Parser(tokens, query).parse_pipeline()
