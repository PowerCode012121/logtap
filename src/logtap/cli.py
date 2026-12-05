"""Command-line interface for logtap."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Sequence

from logtap import __version__
from logtap.dsl import parse_query
from logtap.engine import stream_files
from logtap.errors import InputFormatError, LogtapError, QuerySyntaxError
from logtap.output import write_output


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="logtap",
        description="Query, aggregate, and cluster structured or unstructured log streams.",
    )
    parser.add_argument(
        "query",
        nargs="?",
        default="",
        help="Pipeline DSL query (e.g. 'status >= 500 | stats count() by route').",
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="Input log files (.log, .jsonl, .gz) or '-' for stdin.",
    )
    parser.add_argument(
        "-f",
        "--format",
        dest="input_format",
        default="auto",
        choices=["auto", "jsonl", "logfmt", "clf", "syslog", "text"],
        help="Input parser format (default: auto).",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="output_format",
        default="table",
        choices=["table", "jsonl", "csv", "markdown", "raw"],
        help="Output format (default: table).",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Print the parsed pipeline AST without reading inputs.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail immediately on malformed input lines.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color sequences in table output.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        query_str = args.query
        files = list(args.files)
        if not args.explain and not files and query_str:
            if query_str == "-" or Path(query_str).is_file():
                files = [query_str]
                query_str = ""

        plan = parse_query(query_str)
        if args.explain:
            sys.stdout.write(plan.explain() + "\n")
            return 0

        if not files and sys.stdin.isatty():
            parser.print_help(sys.stderr)
            return 2

        records = stream_files(
            files,
            query_str,
            fmt=args.input_format,
            strict=args.strict,
        )
        write_output(
            records,
            output_format=args.output_format,
            stream=sys.stdout,
            no_color=args.no_color,
        )
        return 0
    except QuerySyntaxError as exc:
        sys.stderr.write(f"syntax error: {exc}\n")
        return 2
    except (InputFormatError, LogtapError, OSError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
