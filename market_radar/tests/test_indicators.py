import math
import unittest

from market_radar.quant import indicators as ind
from market_radar.scanner.normalize import robust_scale


class IndicatorTests(unittest.TestCase):
    def test_ema_seed_and_recursion(self):
        e = ind.ema([1, 2, 3, 4, 5], 3)
        self.assertEqual(e[:2], [None, None])
        self.assertAlmostEqual(e[2], 2.0)
        self.assertAlmostEqual(e[3], 4 * 0.5 + 2.0 * 0.5)
        self.assertAlmostEqual(e[4], 5 * 0.5 + 3.0 * 0.5)

    def test_ema_short_input(self):
        self.assertEqual(ind.ema([1, 2], 5), [None, None])

    def test_atr_wilder_constant_range(self):
        n = 30
        h, l, c = [11.0] * n, [9.0] * n, [10.0] * n
        a = ind.atr(h, l, c, 14)
        self.assertIsNone(a[13])
        self.assertAlmostEqual(a[14], 2.0)
        self.assertAlmostEqual(a[-1], 2.0)

    def test_atr_known_value(self):
        # TR = max(h-l, |h-pc|, |l-pc|)
        h, l, c = [10, 12, 13], [8, 9, 10], [9, 11, 12]
        self.assertEqual(ind.true_range(h, l, c), [2, 3, 3])
        self.assertAlmostEqual(ind.atr(h, l, c, 2)[2], 3.0)

    def test_adx_trending_vs_flat(self):
        up = [100 + i for i in range(80)]
        a = ind.adx([x + 1 for x in up], [x - 1 for x in up], up, 14)
        self.assertGreater(a[-1], 90)
        self.assertIsNone(a[26])
        self.assertIsNotNone(a[27])
        flat = [100 + (1 if i % 2 else -1) for i in range(80)]
        self.assertLess(ind.adx([x + 0.5 for x in flat], [x - 0.5 for x in flat], flat, 14)[-1], 20)

    def test_causality(self):
        base = [100 + math.sin(i / 3) * 5 for i in range(100)]
        a1 = ind.ema(base, 10)
        a2 = ind.ema(base + [1e6], 10)
        self.assertEqual(a1, a2[:-1])

    def test_stdev_and_returns(self):
        self.assertIsNone(ind.stdev([1.0]))
        self.assertAlmostEqual(ind.log_returns([1, math.e])[0], 1.0)


class RobustScaleTests(unittest.TestCase):
    def test_outlier_does_not_compress_others(self):
        base = [float(i) for i in range(1, 21)]
        plain = robust_scale(base)
        with_out = robust_scale(base + [1e9])
        for a, b in zip(plain, with_out[:-1]):
            self.assertAlmostEqual(a, b, delta=0.06)
        self.assertEqual(with_out[-1], 1.0)

    def test_constant_gives_half_and_range(self):
        self.assertEqual(robust_scale([2.0, 2.0, 2.0]), [0.5] * 3)
        self.assertTrue(all(0 <= v <= 1 for v in robust_scale([1, 2, 3, 100, -50])))

    def test_rejects_nan(self):
        with self.assertRaises(ValueError):
            robust_scale([1.0, float("nan")])


if __name__ == "__main__":
    unittest.main()
