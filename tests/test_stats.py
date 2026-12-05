import math
import random
import statistics
import unittest

from logtap.stats import P2Quantile, WelfordAccumulator


class StatsTests(unittest.TestCase):
    def test_welford_numerical_stability_large_offset(self) -> None:
        # Values near 1e9 cause catastrophic cancellation in naive sum-of-squares formulas.
        base = 1_000_000_000.0
        samples = [base + 4.0, base + 7.0, base + 13.0, base + 16.0]
        acc = WelfordAccumulator()
        for val in samples:
            acc.add(val)

        self.assertEqual(acc.count, 4)
        self.assertEqual(acc.min_val, base + 4.0)
        self.assertEqual(acc.max_val, base + 16.0)
        self.assertAlmostEqual(acc.mean, base + 10.0, places=6)
        self.assertAlmostEqual(acc.stdev() or 0.0, statistics.stdev(samples), places=6)

    def test_p2_quantile_exact_for_small_n(self) -> None:
        q = P2Quantile(0.95)
        data = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
        for x in data:
            q.add(x)
        # Exact linear interpolation at pos = 0.95 * 9 = 8.55 -> 90 + 0.55 * 10 = 95.5
        self.assertAlmostEqual(q.result() or 0.0, 95.5, places=6)

    def test_p2_quantile_large_stream_accuracy(self) -> None:
        rng = random.Random(42)
        data = [rng.expovariate(1.0 / 50.0) for _ in range(10_000)]

        p50 = P2Quantile(0.50)
        p95 = P2Quantile(0.95)
        for val in data:
            p50.add(val)
            p95.add(val)

        sorted_data = sorted(data)
        exact_p50 = sorted_data[int(0.50 * (len(sorted_data) - 1))]
        exact_p95 = sorted_data[int(0.95 * (len(sorted_data) - 1))]

        est_p50 = p50.result()
        est_p95 = p95.result()
        self.assertIsNotNone(est_p50)
        self.assertIsNotNone(est_p95)
        assert est_p50 is not None and est_p95 is not None

        self.assertLess(abs(est_p50 - exact_p50) / exact_p50, 0.03)
        self.assertLess(abs(est_p95 - exact_p95) / exact_p95, 0.03)

    def test_empty_and_nan_handling(self) -> None:
        acc = WelfordAccumulator()
        acc.add(math.nan)
        self.assertEqual(acc.count, 0)
        self.assertIsNone(acc.stdev())

        q = P2Quantile(0.5)
        q.add(math.nan)
        self.assertIsNone(q.result())


if __name__ == "__main__":
    unittest.main()
