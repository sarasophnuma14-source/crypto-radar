import unittest

from market_radar.backtesting.ema20_backtest import (BacktestConfig, Ema20Backtester, bootstrap_ci, full_report, make_instrument,
                                                     metrics, segment, split_times, synthetic_candles, verdict, walk_forward)
from market_radar.risk.manager import RiskParams
from market_radar.strategies.ema20_retest import Ema20Params

from .ema20_fixtures import S, long_signal_candles, mk

CFG = BacktestConfig(strategy=Ema20Params(min_slope_per_bar=0.0))
INST = {"BTCUSDT": make_instrument("BTCUSDT", tick="0.01")}


def run(extra, cfg=CFG, base=None):
    cs = (base or long_signal_candles()) + extra
    bt = Ema20Backtester(INST, cfg)
    bt.run(cs)
    return bt, cs


def nxt(cs, o, h, l, c):
    return mk(len(cs), o, h, l, c)


class ExecutionRulesTests(unittest.TestCase):
    def setUp(self):
        self.base = long_signal_candles()
        self.confirm = self.base[-1]

    def test_entry_is_next_open_not_confirmation_close(self):
        o = self.confirm.close + 0.3
        bt, _ = run([nxt(self.base, o, o + 0.1, o - 0.05, o)], base=self.base)
        t = bt.trades[0]
        self.assertEqual(t.entry_time_ms, self.confirm.close_time_ms + 1)
        k = CFG.risk.slippage_bps / 1e4
        self.assertAlmostEqual(t.entry, o * (1 + k), places=2)
        self.assertNotAlmostEqual(t.entry, self.confirm.close * (1 + k), places=2)

    def test_no_trade_without_next_candle(self):
        bt, _ = run([], base=self.base)
        self.assertEqual(bt.trades, [])

    def test_gap_in_data_discards_signal(self):
        c = mk(len(self.base) + 5, 120, 121, 119, 120)
        bt, _ = run([c], base=self.base)
        self.assertEqual(bt.trades, [])

    def test_stop_first_when_both_levels_hit_in_same_bar(self):
        o = self.confirm.close
        wide = nxt(self.base, o, o + 50, o - 50, o)
        bt, _ = run([wide], base=self.base)
        t = bt.trades[0]
        self.assertEqual(t.exit_reason, "STOP")
        self.assertLess(t.net_pnl, 0)

    def test_gap_through_stop_fills_at_open(self):
        o = self.confirm.close
        c1 = nxt(self.base, o, o + 0.1, o - 0.1, o)
        gap = mk(len(self.base) + 1, 90.0, 91.0, 89.0, 90.0)
        bt, _ = run([c1, gap], base=self.base)
        t = bt.trades[0]
        self.assertEqual(t.exit_reason, "STOP")
        self.assertLess(t.exit, t.stop)
        self.assertLess(t.exit, 90.0 + 1e-9)

    def test_take_profit_net_of_fees_and_slippage(self):
        o = self.confirm.close
        c1 = nxt(self.base, o, o + 0.05, o - 0.05, o)
        bt0, _ = run([c1], base=self.base)           # sin velas de salida: END_OF_DATA, para leer el plan
        tp = bt0.trades[0].take_profit
        c2 = mk(len(self.base) + 1, o, tp + 1, o - 0.05, tp)
        bt, _ = run([c1, c2], base=self.base)
        t = bt.trades[0]
        self.assertEqual(t.exit_reason, "TAKE_PROFIT")
        self.assertGreater(t.fees, 0)
        self.assertGreater(t.slippage, 0)
        self.assertAlmostEqual(t.net_pnl, t.gross_pnl - t.fees, places=6)
        self.assertLess(t.net_pnl, 2 * t.risk_money)       # los costes reducen el 2R teórico
        self.assertGreater(t.net_pnl, 0)

    def test_risk_per_trade_at_most_one_percent(self):
        o = self.confirm.close
        wide = nxt(self.base, o, o + 50, o - 50, o)
        bt, _ = run([wide], base=self.base)
        t = bt.trades[0]
        self.assertLessEqual(t.risk_money, CFG.initial_equity * 0.01 * (1 + 1e-9))
        self.assertLessEqual(-t.net_pnl, t.risk_money * 1.05)  # pérdida en stop ≈ riesgo estimado

    def test_timeout_closes_position(self):
        cfg = BacktestConfig(strategy=CFG.strategy, max_hold_bars=3)
        o = self.confirm.close
        extra, cs = [], list(self.base)
        for k in range(5):
            c = mk(len(cs), o, o + 0.02, o - 0.02, o)
            extra.append(c); cs.append(c)
        bt, _ = run(extra, cfg, base=self.base)
        self.assertEqual(bt.trades[0].exit_reason, "TIMEOUT")
        self.assertEqual(bt.trades[0].bars_held, 3)

    def test_out_of_order_candles_rejected(self):
        bt = Ema20Backtester(INST, CFG)
        bt.on_candle(mk(5, 1, 1, 1, 1))
        with self.assertRaises(ValueError):
            bt.on_candle(mk(3, 1, 1, 1, 1))


class CausalityTests(unittest.TestCase):
    def test_future_data_does_not_change_past_trades(self):
        cs = synthetic_candles("BTCUSDT", 6000, 3, price=100.0)
        full = Ema20Backtester(INST, CFG)
        full.run(cs)
        cut = 3000
        part = Ema20Backtester(INST, CFG)
        part.run(cs[:cut])
        limit = cs[cut - 1].close_time_ms
        a = [(t.signal_id, t.entry_time_ms, t.entry) for t in full.trades if t.exit_time_ms < limit - 3600_000 * 12]
        b = [(t.signal_id, t.entry_time_ms, t.entry) for t in part.trades if t.exit_time_ms < limit - 3600_000 * 12]
        self.assertTrue(a)
        self.assertEqual(a, b)

    def test_deterministic(self):
        cs = synthetic_candles("BTCUSDT", 4000, 9)
        r1 = Ema20Backtester(INST, CFG); r1.run(cs)
        r2 = Ema20Backtester(INST, CFG); r2.run(cs)
        self.assertEqual([t.net_pnl for t in r1.trades], [t.net_pnl for t in r2.trades])

    def test_costs_always_reduce_result(self):
        cs = synthetic_candles("BTCUSDT", 8000, 5)
        free = Ema20Backtester(INST, BacktestConfig(strategy=CFG.strategy, risk=RiskParams(taker_fee_bps=0, slippage_bps=0)))
        free.run(cs)
        paid = Ema20Backtester(INST, CFG); paid.run(cs)
        self.assertGreater(sum(t.fees for t in paid.trades), 0)
        self.assertEqual(sum(t.fees for t in free.trades), 0)


class ValidationTests(unittest.TestCase):
    def trades(self):
        bt = Ema20Backtester(INST, CFG)
        cs = synthetic_candles("BTCUSDT", 15000, 2)
        bt.run(cs)
        return bt.trades, cs[0].open_time_ms, cs[-1].close_time_ms

    def test_segments_are_disjoint_ordered_and_complete(self):
        tr, a, b = self.trades()
        seg = segment(tr, a, b)
        self.assertEqual(sum(len(v) for v in seg.values()), len(tr))
        c1, c2 = split_times(a, b)
        self.assertTrue(all(t.entry_time_ms < c1 for t in seg["development"]))
        self.assertTrue(all(c1 <= t.entry_time_ms < c2 for t in seg["validation"]))
        self.assertTrue(all(t.entry_time_ms >= c2 for t in seg["oos"]))

    def test_oos_hidden_by_default(self):
        tr, a, b = self.trades()
        self.assertIsInstance(full_report(tr, a, b)["oos"], str)
        self.assertIsInstance(full_report(tr, a, b, reveal_oos=True)["oos"], dict)

    def test_verdict_inconclusive_with_few_trades_and_never_proves(self):
        tr, a, b = self.trades()
        self.assertEqual(verdict(tr[:5])["verdict"], "INCONCLUSIVE")
        self.assertNotIn(verdict(tr, min_trades=1)["verdict"], ("PROVEN", "EDGE"))

    def test_metrics_math(self):
        tr, a, b = self.trades()
        m = metrics(tr)
        self.assertEqual(m["trades"], len(tr))
        self.assertAlmostEqual(m["net_pnl"], sum(t.net_pnl for t in tr))
        self.assertAlmostEqual(m["fees"], sum(t.fees for t in tr))
        self.assertTrue(0 <= m["max_drawdown"] <= 1)
        self.assertEqual(len(walk_forward(tr, a, b, 4)), 4)

    def test_bootstrap_reproducible(self):
        v = [1.0, -1.0, 2.0, -1.0, 0.5, -1.0]
        self.assertEqual(bootstrap_ci(v), bootstrap_ci(v))


if __name__ == "__main__":
    unittest.main()
