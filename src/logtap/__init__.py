"""Streaming structured log query engine and template miner."""

from __future__ import annotations

from logtap.drain import DrainMiner, LogCluster
from logtap.dsl import QueryPlan, parse_query
from logtap.engine import query, run_pipeline, stream_files, stream_query
from logtap.errors import (
    EvaluationError,
    InputFormatError,
    LogtapError,
    QuerySyntaxError,
)
from logtap.formats import (
    CommonLogParser,
    FormatDetector,
    JsonLinesParser,
    LogfmtParser,
    SyslogParser,
    TextParser,
)
from logtap.stats import P2Quantile, WelfordAccumulator
from logtap.types import ByteSize, Duration, LogRecord

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ByteSize",
    "CommonLogParser",
    "DrainMiner",
    "Duration",
    "EvaluationError",
    "FormatDetector",
    "InputFormatError",
    "JsonLinesParser",
    "LogCluster",
    "LogRecord",
    "LogfmtParser",
    "LogtapError",
    "P2Quantile",
    "QueryPlan",
    "QuerySyntaxError",
    "SyslogParser",
    "TextParser",
    "WelfordAccumulator",
    "parse_query",
    "query",
    "run_pipeline",
    "stream_files",
    "stream_query",
]
