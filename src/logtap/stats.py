"""Streaming statistical accumulators and grouped aggregation engine."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from logtap.types import coerce_number, format_timestamp


class WelfordAccumulator:
    """Single-pass O(1) memory accumulator for count, sum, mean, min, max, and stdev."""

    __slots__ = ("count", "total", "mean", "_m2", "min_val", "max_val")

    def __init__(self) -> None:
        self.count: int = 0
        self.total: float = 0.0
        self.mean: float = 0.0
        self._m2: float = 0.0
        self.min_val: float | None = None
        self.max_val: float | None = None

    def add(self, value: float) -> None:
        if math.isnan(value):
            return
        self.count += 1
        self.total += value
        delta = value - self.mean
        self.mean += delta / self.count
        delta2 = value - self.mean
        self._m2 += delta * delta2
        if self.min_val is None or value < self.min_val:
            self.min_val = value
        if self.max_val is None or value > self.max_val:
            self.max_val = value

    def variance(self, *, sample: bool = True) -> float | None:
        if self.count == 0:
            return None
        if self.count == 1:
            return 0.0
        denom = (self.count - 1) if sample else self.count
        return max(0.0, self._m2 / denom)

    def stdev(self, *, sample: bool = True) -> float | None:
        var = self.variance(sample=sample)
        return math.sqrt(var) if var is not None else None


class P2Quantile:
    """Streaming quantile estimator combining exact sorting for small N with Jain-Chlamtac P2."""

    __slots__ = ("p", "exact_limit", "count", "_exact", "_p2_ready", "_q", "_n", "_np", "_dn")

    def __init__(self, p: float, *, exact_limit: int = 256) -> None:
        if not 0.0 < p < 1.0:
            raise ValueError(f"quantile p must be strictly between 0 and 1, got {p}")
        self.p = float(p)
        self.exact_limit = max(5, exact_limit)
        self.count: int = 0
        self._exact: list[float] | None = []
        self._p2_ready: bool = False
        self._q: list[float] = []
        self._n: list[int] = [0, 1, 2, 3, 4]
        self._dn: list[float] = [0.0, self.p / 2.0, self.p, (1.0 + self.p) / 2.0, 1.0]
        self._np: list[float] = [0.0, 2.0 * self.p, 4.0 * self.p, 2.0 + 2.0 * self.p, 4.0]

    def add(self, value: float) -> None:
        if math.isnan(value):
            return
        self.count += 1

        if self._exact is not None:
            if len(self._exact) < self.exact_limit:
                self._exact.append(value)
                if len(self._exact) == 5 and not self._p2_ready:
                    self._q = sorted(self._exact)
                    self._p2_ready = True
                elif self._p2_ready:
                    self._p2_update(value)
                return
            self._exact = None

        self._p2_update(value)

    def _p2_update(self, value: float) -> None:
        q = self._q
        n = self._n
        np = self._np
        dn = self._dn

        if value < q[0]:
            q[0] = value
            k = 0
        elif value < q[1]:
            k = 0
        elif value < q[2]:
            k = 1
        elif value < q[3]:
            k = 2
        elif value <= q[4]:
            k = 3
        else:
            q[4] = value
            k = 3

        for i in range(k + 1, 5):
            n[i] += 1
        for i in range(5):
            np[i] += dn[i]

        for i in range(1, 4):
            d = np[i] - n[i]
            if (d >= 1.0 and n[i + 1] - n[i] > 1) or (d <= -1.0 and n[i - 1] - n[i] < -1):
                sign = 1 if d >= 0.0 else -1
                q_parabolic = q[i] + (sign / (n[i + 1] - n[i - 1])) * (
                    (n[i] - n[i - 1] + sign) * (q[i + 1] - q[i]) / (n[i + 1] - n[i])
                    + (n[i + 1] - n[i] - sign) * (q[i] - q[i - 1]) / (n[i] - n[i - 1])
                )
                if q[i - 1] < q_parabolic < q[i + 1]:
                    q[i] = q_parabolic
                else:
                    q[i] = q[i] + sign * (q[i + sign] - q[i]) / (n[i + sign] - n[i])
                n[i] += sign

    def result(self) -> float | None:
        if self.count == 0:
            return None
        if self._exact is not None:
            sorted_vals = sorted(self._exact)
            if len(sorted_vals) == 1:
                return sorted_vals[0]
            pos = self.p * (len(sorted_vals) - 1)
            lo = int(math.floor(pos))
            hi = int(math.ceil(pos))
            if lo == hi:
                return sorted_vals[lo]
            frac = pos - lo
            return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])
        return self._q[2]


@dataclass(slots=True)
class AggSpec:
    """Definition of a single aggregation function inside stats or timechart."""

    func: str
    field: str | None
    alias: str
    param: float | None = None


class MetricBucket:
    """Holds per-group accumulators for one stats/timechart group."""

    __slots__ = ("total_rows", "numeric", "quantiles", "distinct_sets", "non_null_counts")

    def __init__(self, specs: list[AggSpec]) -> None:
        self.total_rows: int = 0
        self.numeric: dict[str, WelfordAccumulator] = {}
        self.quantiles: dict[tuple[str, float], P2Quantile] = {}
        self.distinct_sets: dict[str, set[Any]] = {}
        self.non_null_counts: dict[str, int] = {}

        for spec in specs:
            if spec.field is None:
                continue
            if spec.func in {"sum", "avg", "mean", "min", "max", "stdev"}:
                self.numeric.setdefault(spec.field, WelfordAccumulator())
            elif spec.func == "pct" and spec.param is not None:
                self.quantiles.setdefault(
                    (spec.field, spec.param),
                    P2Quantile(spec.param),
                )
            elif spec.func in {"dc", "distinct"}:
                self.distinct_sets.setdefault(spec.field, set())
            elif spec.func == "count":
                self.non_null_counts.setdefault(spec.field, 0)

    def update(self, resolver: Any, record: Any) -> None:
        self.total_rows += 1
        numeric_cache: dict[str, float | None] = {}

        for fld, acc in self.numeric.items():
            if fld not in numeric_cache:
                found, val = resolver(record.fields, fld)
                numeric_cache[fld] = coerce_number(val) if found else None
            num = numeric_cache[fld]
            if num is not None:
                acc.add(num)

        for (fld, _q), estimator in self.quantiles.items():
            if fld not in numeric_cache:
                found, val = resolver(record.fields, fld)
                numeric_cache[fld] = coerce_number(val) if found else None
            num = numeric_cache[fld]
            if num is not None:
                estimator.add(num)

        for fld, seen in self.distinct_sets.items():
            found, val = resolver(record.fields, fld)
            if found and val is not None:
                seen.add(val if isinstance(val, (str, int, float, bool)) else str(val))

        for fld in self.non_null_counts:
            found, val = resolver(record.fields, fld)
            if found and val is not None:
                self.non_null_counts[fld] += 1

    def finalize(self, spec: AggSpec) -> Any:
        if spec.func == "count":
            if spec.field is None:
                return self.total_rows
            return self.non_null_counts.get(spec.field, 0)
        if spec.func in {"dc", "distinct"} and spec.field is not None:
            return len(self.distinct_sets.get(spec.field, set()))
        if spec.func == "pct" and spec.field is not None and spec.param is not None:
            val = self.quantiles[(spec.field, spec.param)].result()
            return round(val, 4) if val is not None else None
        if spec.field is None:
            return None
        acc = self.numeric.get(spec.field)
        if acc is None or acc.count == 0:
            return None
        if spec.func == "sum":
            return round(acc.total, 6) if not acc.total.is_integer() else int(acc.total)
        if spec.func in {"avg", "mean"}:
            return round(acc.mean, 4)
        if spec.func == "min":
            return acc.min_val
        if spec.func == "max":
            return acc.max_val
        if spec.func == "stdev":
            val = acc.stdev()
            return round(val, 4) if val is not None else None
        return None


@dataclass(slots=True)
class AggregatorGroup:
    """Manages grouped streaming aggregations across LogRecord streams."""

    specs: list[AggSpec]
    group_by: list[str]
    span_seconds: float | None = None
    _buckets: dict[tuple[Any, ...], MetricBucket] = field(default_factory=dict)

    def add(self, resolver: Any, record: Any) -> None:
        key_parts: list[Any] = []
        if self.span_seconds is not None:
            if record.timestamp is None:
                return
            bucket_ts = math.floor(record.timestamp / self.span_seconds) * self.span_seconds
            key_parts.append(bucket_ts)

        for fld in self.group_by:
            found, val = resolver(record.fields, fld)
            if not found or val is None:
                key_parts.append(None)
            elif isinstance(val, (str, int, float, bool)):
                key_parts.append(val)
            else:
                key_parts.append(str(val))

        key = tuple(key_parts)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = MetricBucket(self.specs)
            self._buckets[key] = bucket
        bucket.update(resolver, record)

    def rows(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        items = list(self._buckets.items())
        if self.span_seconds is not None:
            items.sort(key=lambda item: item[0][0])

        for key, bucket in items:
            row: dict[str, Any] = {}
            idx = 0
            if self.span_seconds is not None:
                row["bucket"] = format_timestamp(float(key[0]))
                idx = 1
            for fld in self.group_by:
                row[fld] = key[idx]
                idx += 1
            for spec in self.specs:
                row[spec.alias] = bucket.finalize(spec)
            results.append(row)
        return results
