import unittest

from logtap.dsl import (
    BinaryExpr,
    ClusterStage,
    EvalStage,
    LimitStage,
    SortStage,
    StatsStage,
    TimechartStage,
    WhereStage,
    parse_query,
)
from logtap.errors import QuerySyntaxError


class DslParserTests(unittest.TestCase):
    def test_empty_query(self) -> None:
        plan = parse_query("")
        self.assertEqual(plan.stages, ())
        self.assertIn("passthrough", plan.explain())

    def test_operator_precedence(self) -> None:
        plan = parse_query('a == 1 or b == 2 and not c == 3')
        self.assertEqual(len(plan.stages), 1)
        where = plan.stages[0]
        self.assertIsInstance(where, WhereStage)
        assert isinstance(where, WhereStage)
        top = where.predicate
        self.assertIsInstance(top, BinaryExpr)
        assert isinstance(top, BinaryExpr)
        self.assertEqual(top.op, "or")
        self.assertIsInstance(top.right, BinaryExpr)
        assert isinstance(top.right, BinaryExpr)
        self.assertEqual(top.right.op, "and")

    def test_leading_stage_vs_field_disambiguation(self) -> None:
        p1 = parse_query("sort -p95_latency, service")
        self.assertIsInstance(p1.stages[0], SortStage)
        assert isinstance(p1.stages[0], SortStage)
        self.assertTrue(p1.stages[0].keys[0].descending)
        self.assertFalse(p1.stages[0].keys[1].descending)

        p2 = parse_query("limit == 10 | head 5")
        self.assertIsInstance(p2.stages[0], WhereStage)
        self.assertIsInstance(p2.stages[1], LimitStage)

    def test_full_pipeline_stages_and_literals(self) -> None:
        q = (
            r'latency > 250ms and payload <= 2MiB and path ~= /\/orders\/\d+/i '
            '| eval slow = true '
            '| stats count(), p95(latency_ms) as p95, pct(latency_ms, 99) as p99 by service '
            '| sort -p95 '
            '| limit 10'
        )
        plan = parse_query(q)
        self.assertEqual(len(plan.stages), 5)
        self.assertIsInstance(plan.stages[0], WhereStage)
        self.assertIsInstance(plan.stages[1], EvalStage)
        self.assertIsInstance(plan.stages[2], StatsStage)
        self.assertIsInstance(plan.stages[3], SortStage)
        self.assertIsInstance(plan.stages[4], LimitStage)
        explained = plan.explain()
        self.assertIn("Stats(", explained)
        self.assertIn("Limit(10)", explained)

    def test_timechart_and_cluster_options(self) -> None:
        plan = parse_query("timechart 5m count() as hits by service | cluster field=msg depth=5 sim=0.6")
        self.assertIsInstance(plan.stages[0], TimechartStage)
        assert isinstance(plan.stages[0], TimechartStage)
        self.assertEqual(plan.stages[0].span_seconds, 300.0)
        self.assertIsInstance(plan.stages[1], ClusterStage)
        assert isinstance(plan.stages[1], ClusterStage)
        self.assertEqual(plan.stages[1].field, "msg")
        self.assertEqual(plan.stages[1].depth, 5)
        self.assertAlmostEqual(plan.stages[1].sim_threshold, 0.6)

    def test_syntax_errors_include_caret_offset(self) -> None:
        with self.assertRaises(QuerySyntaxError) as ctx:
            parse_query('status == "unterminated')
        self.assertIn("^", str(ctx.exception))

        with self.assertRaises(QuerySyntaxError):
            parse_query("status == 200 |")

        with self.assertRaises(QuerySyntaxError):
            parse_query("stats sum() by service")


if __name__ == "__main__":
    unittest.main()
