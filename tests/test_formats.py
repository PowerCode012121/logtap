import unittest

from logtap.errors import InputFormatError
from logtap.formats import (
    CommonLogParser,
    FormatDetector,
    JsonLinesParser,
    LogfmtParser,
    SyslogParser,
    TextParser,
)


class FormatParserTests(unittest.TestCase):
    def test_jsonl_nested_and_timestamp(self) -> None:
        parser = JsonLinesParser()
        rec = parser.parse_line(
            '{"timestamp": "2026-12-05T10:15:30Z", "http": {"status": 502, "headers": [{"name": "x-req"}]}}'
        )
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.fields["http"]["status"], 502)
        self.assertIsNotNone(rec.timestamp)

    def test_jsonl_malformed_non_strict_vs_strict(self) -> None:
        parser = JsonLinesParser()
        rec = parser.parse_line("{bad json", line_no=3, source="test.log", strict=False)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.fields["_parse_error"], "invalid_json")

        with self.assertRaises(InputFormatError):
            parser.parse_line("{bad json", line_no=3, source="test.log", strict=True)

    def test_logfmt_quoted_escapes_and_types(self) -> None:
        parser = LogfmtParser()
        rec = parser.parse_line(
            r'ts=2026-12-05T10:00:00Z level=warn retries=3 ratio=0.75 ok=true code="200" msg="hello \"world\"\nnext" flag'
        )
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.fields["level"], "warn")
        self.assertEqual(rec.fields["retries"], 3)
        self.assertEqual(rec.fields["ratio"], 0.75)
        self.assertIs(rec.fields["ok"], True)
        self.assertEqual(rec.fields["code"], "200")
        self.assertEqual(rec.fields["msg"], 'hello "world"\nnext')
        self.assertIs(rec.fields["flag"], True)
        self.assertIsNotNone(rec.timestamp)

    def test_clf_combined_access_log(self) -> None:
        parser = CommonLogParser()
        line = '203.0.113.10 - alice [05/Dec/2026:10:00:00 +0000] "GET /api/v1/orders HTTP/1.1" 200 1540 "https://app.example" "curl/8.0"'
        rec = parser.parse_line(line)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.fields["ip"], "203.0.113.10")
        self.assertEqual(rec.fields["user"], "alice")
        self.assertEqual(rec.fields["method"], "GET")
        self.assertEqual(rec.fields["path"], "/api/v1/orders")
        self.assertEqual(rec.fields["status"], 200)
        self.assertEqual(rec.fields["bytes"], 1540)
        self.assertEqual(rec.fields["user_agent"], "curl/8.0")
        self.assertIsNotNone(rec.timestamp)

    def test_syslog_rfc5424_and_bsd(self) -> None:
        parser = SyslogParser()
        r5424 = parser.parse_line(
            "<35>1 2026-12-05T10:00:00Z web-01 checkout 412 ID9 - Upstream timed out"
        )
        assert r5424 is not None
        self.assertEqual(r5424.fields["facility"], 4)
        self.assertEqual(r5424.fields["severity"], 3)
        self.assertEqual(r5424.fields["level"], "err")
        self.assertEqual(r5424.fields["app"], "checkout")
        self.assertEqual(r5424.fields["pid"], 412)
        self.assertEqual(r5424.fields["message"], "Upstream timed out")

        r3164 = parser.parse_line("Dec  5 10:00:01 db-01 postgres[902]: checkpoint complete")
        assert r3164 is not None
        self.assertEqual(r3164.fields["host"], "db-01")
        self.assertEqual(r3164.fields["app"], "postgres")
        self.assertEqual(r3164.fields["pid"], 902)
        self.assertEqual(r3164.fields["message"], "checkpoint complete")

    def test_text_parser_and_auto_detector(self) -> None:
        detector = FormatDetector()
        sample = [
            "",
            'level=info service=billing latency=12',
            'level=error service=billing latency=320',
        ]
        records = list(detector.parse_stream(sample, fmt="auto"))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1].fields["service"], "billing")
        self.assertEqual(records[1].fields["latency"], 320)

        text_rec = TextParser().parse_line("2026-12-05T10:00:00Z [ERROR] Connection pool exhausted")
        assert text_rec is not None
        self.assertEqual(text_rec.fields["level"], "error")
        self.assertEqual(text_rec.fields["message"], "Connection pool exhausted")


if __name__ == "__main__":
    unittest.main()
