# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-05

### Added

- Pipeline DSL lexer and recursive-descent parser (`where`, `eval`, `select`, `exclude`, `stats`, `timechart`, `top`, `cluster`, `sort`, `dedup`, `limit`, `head`, `tail`).
- Auto-detecting streaming parsers for JSONL, `logfmt`, Apache/Nginx Common & Combined access logs, RFC 5424/3164 syslog, and plain text.
- Streaming Welford variance/stdev accumulator and hybrid exact + P² O(1)-memory quantile estimator.
- Drain-style fixed-depth prefix tree log template miner (`cluster`) with typed token masking.
- CLI supporting file inputs, `.gz` streams, stdin, `--explain`, and `table`/`jsonl`/`csv`/`markdown`/`raw` output formats.
