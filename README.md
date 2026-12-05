# logtap

Streaming structured log query engine, aggregator, and template miner written in pure Python (3.11+) with zero external dependencies.

`logtap` lets you filter, transform, aggregate, and cluster JSONL, `logfmt`, Apache/Nginx access logs, syslog streams, and plain text logs from files, `.gz` archives, or `stdin` using a concise pipe-based DSL.

## Features

- **Auto-detecting streaming parsers**: JSON Lines (`jsonl`), `logfmt`, Common/Combined HTTP access logs (`clf`), RFC 5424 / BSD 3164 `syslog`, and prefixed plain `text`.
- **Pipeline query DSL**: recursive-descent expression and stage parser supporting nested dotted/indexed paths (`http.headers[0].name`), duration literals (`250ms`, `5m`), byte-size literals (`64KB`, `2MiB`), regex matching (`~=`), and computed fields (`eval`).
- **O(1)-memory streaming stats**: Welford online variance/standard deviation and a hybrid exact + Jain-Chlamtac $P^2$ streaming quantile estimator (`p50`, `p90`, `p95`, `p99`, `pct(field, q)`).
- **Drain-style log template clustering**: `cluster` builds a fixed-depth prefix tree with typed parameter masking (`<UUID>`, `<IP>`, `<TIME>`, `<HEX>`, `<NUM>`) to surface high-volume message patterns.
- **Lazy execution**: stateless stages (`where`, `eval`, `select`, `exclude`, `dedup`, `limit`) stream lazily and terminate early on `limit` / `head`.
- **Multiple output formats**: aligned terminal `table`, `jsonl`, `csv`, `markdown`, and `raw`, with automatic `NO_COLOR` / non-TTY color suppression.

## Installation

```bash
pip install .
```

Or run directly from a checkout without installing:

```bash
PYTHONPATH=src python -m logtap --help
```

## Quick Start

Filter slow 5xx responses from an application JSONL log and aggregate p95 latency per route:

```bash
logtap 'status >= 500 or latency > 250ms | stats count(), avg(latency_ms) as avg_ms, p95(latency_ms) as p95_ms by route | sort -p95_ms | limit 10' app.jsonl
```

Discover recurring log templates in mixed text or syslog streams:

```bash
logtap 'level in ["warn", "error"] | cluster field=message depth=4 sim=0.4' service.log.gz
```

Bucket error counts into 5-minute time windows and emit Markdown:

```bash
logtap 'status >= 500 | timechart 5m count() as errors by service' -o markdown gateway.log
```

Inspect the parsed AST before running against a large archive:

```bash
logtap 'service == "checkout" and msg ~= /timeout/i | top 5 host' --explain
```

## Query DSL Reference

A query consists of an optional leading filter expression (or explicit `where`) followed by `|`-delimited pipeline stages.

### Pipeline Stages

| Stage | Description | Example |
|---|---|---|
| `where <expr>` | Keep matching records (leading `where` keyword is optional) | `status >= 400 and method == "POST"` |
| `eval <k> = <expr>, ...` | Compute or overwrite fields | `eval slow = latency_ms > 200, path_len = len(path)` |
| `select <f> [as <a>], ...` | Project specific fields (`fields` alias supported) | `select ts, service, status as code` |
| `exclude <f>, ...` | Drop fields from each record | `exclude raw_payload, debug` |
| `stats <aggs> [by <f>, ...]` | Group and aggregate records | `stats count(), p95(latency_ms), stdev(latency_ms) by route` |
| `timechart <span> <aggs> [by <f>, ...]` | Bucket events by timestamp interval | `timechart 5m count(), avg(duration_ms) by region` |
| `top [N] <f>, ...` | Frequency table with count and percentage (default `N=10`) | `top 5 status, route` |
| `cluster [field=f] [depth=4] [sim=0.4]` | Cluster log messages into parameterized templates | `cluster field=message sim=0.5` |
| `sort [-|+]<f>, ...` | Stable multi-key sort (`-` for descending) | `sort -count, service` |
| `dedup <f>, ...` | Keep first record seen per field tuple | `dedup request_id` |
| `limit <N>` / `head <N>` | Stop stream after `N` records | `limit 25` |
| `tail <N>` | Keep only the last `N` records | `tail 50` |

### Expressions and Functions

- **Boolean & comparisons**: `and`, `or`, `not`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `~=` (or `~`), `!~`, `in`, `not in`, `contains`, `startswith`, `endswith`
- **Arithmetic**: `+`, `-`, `*`, `/`, `%` (with `+` also supporting string concatenation)
- **Literals**: strings (`"..."`, `'...'`), regex (`/pattern/ims`), numbers, booleans (`true`, `false`), `null`, lists (`[200, 201]`), durations (`ns`, `us`, `ms`, `s`, `m`, `h`, `d`), byte sizes (`b`, `kb`, `mb`, `gb`, `tb`, `kib`, `mib`, `gib`, `tib`)
- **Aggregations**: `count()`, `count(f)`, `dc(f)` / `distinct(f)`, `sum(f)`, `avg(f)` / `mean(f)`, `min(f)`, `max(f)`, `stdev(f)`, `p50(f)`..`p99(f)`, `pct(f, q)`
- **Scalar functions**: `exists(f)`, `coalesce(a, b, ...)`, `lower(s)`, `upper(s)`, `trim(s)`, `len(x)`, `abs(n)`, `round(n[, d])`, `int(x)`, `float(x)`, `str(x)`, `substr(s, start[, len])`, `split(s, sep[, idx])`, `replace(s, old, new)`, `contains(a, b)`
- **Virtual fields**: `_raw`, `_line`, `_source`, `_ts`

## Supported Input Formats

- `auto` (default): probes the first 20 non-empty lines and selects the best matching parser per file/stream.
- `jsonl`: JSON objects per line; nested keys and list indices resolve via `a.b[0].c`.
- `logfmt`: quoted/escaped `key=value` pairs with automatic boolean and numeric inference.
- `clf`: Apache/Nginx Common and Combined HTTP access logs.
- `syslog`: RFC 5424 and BSD RFC 3164 lines, decoding `facility`, `severity`, and `level`.
- `text`: timestamp and log-level prefix extraction with raw message fallback.

## Python Library API

```python
from logtap import DrainMiner, query, stream_query

lines = [
    '{"ts": "2026-12-05T10:00:00Z", "service": "api", "status": 200, "latency_ms": 18}',
    '{"ts": "2026-12-05T10:00:02Z", "service": "api", "status": 502, "latency_ms": 412}',
    '{"ts": "2026-12-05T10:00:04Z", "service": "auth", "status": 500, "latency_ms": 95}',
]

rows = query(lines, 'status >= 500 | stats count(), p95(latency_ms) as p95 by service')
for row in rows:
    print(row.fields)

miner = DrainMiner(depth=4, sim_threshold=0.4)
for msg in [
    "User 1042 signed in from 10.0.4.12",
    "User 2099 signed in from 10.0.8.44",
]:
    miner.add_message(msg)

for cluster in miner.clusters():
    print(cluster.count, cluster.template)
```

## CLI Options

```text
usage: logtap [-h] [-f {auto,jsonl,logfmt,clf,syslog,text}]
              [-o {table,jsonl,csv,markdown,raw}] [--explain] [--strict]
              [--no-color] [--version]
              [query] [files ...]
```

Exit codes: `0` on success, `1` on I/O or runtime error, `2` on query syntax or CLI usage error.

## Running Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
