import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest

from logtap import query, stream_query
from logtap.cli import main as cli_main
from logtap.output import render_csv, render_markdown, render_table


SAMPLE_JSONL = [
    '{"ts": "2026-12-05T10:00:00Z", "service": "api", "http": {"method": "GET", "status": 200, "route": "/items"}, "latency": "18ms", "latency_ms": 18, "req_id": "r1"}',
    '{"ts": "2026-12-05T10:01:00Z", "service": "api", "http": {"method": "POST", "status": 502, "route": "/orders"}, "latency": "410ms", "latency_ms": 410, "req_id": "r2"}',
    '{"ts": "2026-12-05T10:02:00Z", "service": "api", "http": {"method": "POST", "status": 502, "route": "/orders"}, "latency": "290ms", "latency_ms": 290, "req_id": "r3"}',
    '{"ts": "2026-12-05T10:06:00Z", "service": "auth", "http": {"method": "POST", "status": 500, "route": "/login"}, "latency": "95ms", "latency_ms": 95, "req_id": "r4"}',
    '{"ts": "2026-12-05T10:06:30Z", "service": "auth", "http": {"method": "POST", "status": 200, "route": "/login"}, "latency": "12ms", "latency_ms": 12, "req_id": "r4"}',
]


class EngineAndCliTests(unittest.TestCase):
    def test_nested_paths_duration_and_stats(self) -> None:
        rows = query(
            SAMPLE_JSONL,
            'http.status >= 500 and latency > 100ms | stats count(), avg(latency_ms) as avg_ms, max(latency_ms) as max_ms by service | sort -count',
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].fields["service"], "api")
        self.assertEqual(rows[0].fields["count"], 2)
        self.assertEqual(rows[0].fields["avg_ms"], 350.0)
        self.assertEqual(rows[0].fields["max_ms"], 410.0)

    def test_lazy_limit_stops_early(self) -> None:
        consumed_explicit = 0

        def _gen_explicit():
            nonlocal consumed_explicit
            for i in range(100):
                consumed_explicit += 1
                yield json.dumps({"idx": i, "ok": i % 2 == 0})

        rows = list(stream_query(_gen_explicit(), "ok == true | limit 3", fmt="jsonl"))
        self.assertEqual([r.fields["idx"] for r in rows], [0, 2, 4])
        self.assertEqual(consumed_explicit, 5)

        consumed_auto = 0

        def _gen_auto():
            nonlocal consumed_auto
            for i in range(100):
                consumed_auto += 1
                yield json.dumps({"idx": i, "ok": i % 2 == 0})

        auto_rows = list(stream_query(_gen_auto(), "ok == true | limit 3", fmt="auto"))
        self.assertEqual([r.fields["idx"] for r in auto_rows], [0, 2, 4])
        self.assertEqual(consumed_auto, 20)

    def test_eval_select_exclude_dedup_tail_and_builtins(self) -> None:
        rows = query(
            SAMPLE_JSONL,
            'dedup req_id | eval upper_svc = upper(service), tag = coalesce(missing_tag, "none") | select req_id, upper_svc as svc, tag | tail 2',
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].fields, {"req_id": "r3", "svc": "API", "tag": "none"})
        self.assertEqual(rows[1].fields, {"req_id": "r4", "svc": "AUTH", "tag": "none"})

        excluded = query(SAMPLE_JSONL[:1], "exclude latency, http | select service")
        self.assertEqual(excluded[0].fields, {"service": "api"})

    def test_timechart_and_top(self) -> None:
        tc = query(SAMPLE_JSONL, "timechart 5m count() as hits by service")
        self.assertEqual(len(tc), 2)
        self.assertEqual(tc[0].fields["bucket"], "2026-12-05T10:00:00Z")
        self.assertEqual(tc[0].fields["hits"], 3)
        self.assertEqual(tc[1].fields["bucket"], "2026-12-05T10:05:00Z")
        self.assertEqual(tc[1].fields["hits"], 2)

        top_rows = query(SAMPLE_JSONL, "top 1 service")
        self.assertEqual(len(top_rows), 1)
        self.assertEqual(top_rows[0].fields["service"], "api")
        self.assertEqual(top_rows[0].fields["count"], 3)
        self.assertEqual(top_rows[0].fields["percent"], 60.0)

    def test_cluster_stage_end_to_end(self) -> None:
        lines = [
            "level=info msg=\"Connected client 10.0.0.1\"",
            "level=info msg=\"Connected client 10.0.0.2\"",
            "level=error msg=\"Timeout on shard 4\"",
        ]
        rows = query(lines, "cluster field=msg")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].fields["count"], 2)
        self.assertEqual(rows[0].fields["template"], "Connected client <IP>")

    def test_output_renderers(self) -> None:
        rows = query(SAMPLE_JSONL[:2], "select service, http.status as status")
        tbl = render_table(rows, color=False)
        self.assertIn("service", tbl)
        self.assertIn("502", tbl)

        md = render_markdown(rows)
        self.assertIn("| service | status |", md)
        self.assertIn("| --- | ---: |", md)

        csv_out = render_csv(rows)
        self.assertEqual(csv_out.splitlines()[0], "service,status")

    def test_cli_with_gzip_and_explain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gz_path = Path(tmp) / "events.jsonl.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
                fh.write("\n".join(SAMPLE_JSONL) + "\n")

            stdout_buf = io.StringIO()
            old_stdout = __import__("sys").stdout
            try:
                __import__("sys").stdout = stdout_buf
                rc = cli_main([
                    "http.status >= 500 | stats count() by service",
                    str(gz_path),
                    "-o",
                    "jsonl",
                ])
            finally:
                __import__("sys").stdout = old_stdout

            self.assertEqual(rc, 0)
            parsed = [json.loads(line) for line in stdout_buf.getvalue().strip().splitlines()]
            self.assertEqual(
                parsed,
                [
                    {"service": "api", "count": 2},
                    {"service": "auth", "count": 1},
                ],
            )

            explain_buf = io.StringIO()
            try:
                __import__("sys").stdout = explain_buf
                rc_explain = cli_main(["status >= 500 | limit 5", "--explain"])
            finally:
                __import__("sys").stdout = old_stdout
            self.assertEqual(rc_explain, 0)
            self.assertIn("Where(", explain_buf.getvalue())

            # Single file argument with omitted query renders parsed records.
            dump_buf = io.StringIO()
            try:
                __import__("sys").stdout = dump_buf
                rc_dump = cli_main([str(gz_path), "-o", "jsonl"])
            finally:
                __import__("sys").stdout = old_stdout
            self.assertEqual(rc_dump, 0)
            self.assertEqual(len(dump_buf.getvalue().strip().splitlines()), 5)

            err_buf = io.StringIO()
            old_stderr = __import__("sys").stderr
            try:
                __import__("sys").stderr = err_buf
                bad_rc = cli_main(["status ==", str(gz_path)])
            finally:
                __import__("sys").stderr = old_stderr
            self.assertEqual(bad_rc, 2)
            self.assertIn("syntax error:", err_buf.getvalue())

    def test_string_operators_arrays_and_extra_aggs(self) -> None:
        lines = [
            json.dumps({
                "service": "gateway",
                "user_id": "u1",
                "latency_ms": 100,
                "path": "/api/v1/orders/42",
                "tags": ["edge", "canary"],
                "headers": [{"name": "x-trace"}],
            }),
            json.dumps({
                "service": "gateway",
                "user_id": "u1",
                "latency_ms": 200,
                "path": "/api/v1/orders/99",
                "tags": ["edge"],
                "headers": [{"name": "x-span"}],
            }),
            json.dumps({
                "service": "gateway",
                "user_id": "u2",
                "latency_ms": 300,
                "path": "/healthz",
                "tags": ["internal"],
                "headers": [{"name": "x-health"}],
            }),
        ]
        matched = query(
            lines,
            'path startswith "/api" and headers[0].name ~= /^x-/ and tags contains "edge" and service not in ["billing"] '
            '| eval ord_id = split(path, "/", 4), prefix = substr(service, 0, 4) '
            '| stats count(), dc(user_id) as users, p50(latency_ms) as p50, stdev(latency_ms) as sd by prefix',
        )
        self.assertEqual(len(matched), 1)
        row = matched[0].fields
        self.assertEqual(row["prefix"], "gate")
        self.assertEqual(row["count"], 2)
        self.assertEqual(row["users"], 1)
        self.assertEqual(row["p50"], 150.0)
        self.assertGreater(row["sd"], 0.0)


if __name__ == "__main__":
    unittest.main()
