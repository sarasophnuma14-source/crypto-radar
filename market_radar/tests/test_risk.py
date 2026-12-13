import math
import unittest
from decimal import Decimal as D
from dataclasses import replace

from market_radar.domain.models import Instrument, Universe
from market_radar.risk import RiskManager, RiskParams, SizingPlan, build_plan
from market_radar.risk.manager import RiskError

INST = Instrument("BTCUSDT", "BTCUSDT", "PERPETUAL", "TRADING", "BTC", "USDT", "USDT", 2, 3, D("0.10"), D("0.001"),
                  D("0.001"), D("1000"), D("100"), None, None, None, Universe.CRYPTO_PERP)
P = RiskParams()
NOW = 1_700_000_000_000


class SizingTests(unittest.TestCase):
    def test_risk_is_one_percent_max_including_costs(self):
        plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, INST, P)
        self.assertIsInstance(plan, SizingPlan)
        self.assertLessEqual(plan.est_risk, 100.0 + 1e-9)
        self.assertGreater(plan.est_risk, 95.0)                      # el redondeo a step no pierde más del ~5 %
        # notional / margen NO son el 1 %
        self.assertGreater(plan.notional, 100.0)

    def test_quantity_rounded_down_to_step(self):
        plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, INST, P)
        self.assertEqual(plan.quantity % INST.step_size, 0)
        plan2 = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, replace(INST, step_size=D("0.01"), min_qty=D("0.01")), P)
        self.assertEqual(plan2.quantity % D("0.01"), 0)
        self.assertLessEqual(plan2.est_risk, 100.0)

    def test_prices_rounded_to_tick_and_tp_is_2r(self):
        plan = build_plan("BTCUSDT", "LONG", 50_000.03, 49_500.07, 10_000.0, INST, P)
        self.assertEqual(plan.stop_price % INST.tick_size, 0)
        self.assertEqual(plan.take_profit % INST.tick_size, 0)
        self.assertLessEqual(plan.stop_price, D("49500.07"))                  # stop long redondeado hacia abajo
        r = plan.entry_effective - plan.stop_price
        self.assertGreaterEqual(plan.take_profit - plan.entry_effective, 2 * r)
        self.assertLess(plan.take_profit - plan.entry_effective, 2 * r + INST.tick_size)

    def test_short_mirrors(self):
        plan = build_plan("BTCUSDT", "SHORT", 50_000.0, 50_500.0, 10_000.0, INST, P)
        self.assertGreater(plan.stop_price, plan.entry_ref)
        self.assertLess(plan.take_profit, plan.entry_ref)
        self.assertLessEqual(plan.est_risk, 100.0 + 1e-9)

    def test_stop_wrong_side_rejected(self):
        self.assertEqual(build_plan("BTCUSDT", "LONG", 50_000.0, 50_100.0, 10_000.0, INST, P).reason, "STOP_WRONG_SIDE")

    def test_stop_too_wide_or_tight(self):
        self.assertEqual(build_plan("BTCUSDT", "LONG", 50_000.0, 40_000.0, 10_000.0, INST, P).reason, "STOP_TOO_WIDE")
        self.assertEqual(build_plan("BTCUSDT", "LONG", 50_000.0, 49_999.9, 10_000.0, INST, P).reason, "STOP_TOO_TIGHT")

    def test_below_min_qty_rejected_not_rounded_up(self):
        r = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 1.0, INST, P)       # riesgo 0,01 USDT
        self.assertEqual(r.reason, "QTY_BELOW_MIN")

    def test_min_notional(self):
        inst = replace(INST, min_notional=D("100000"))
        self.assertEqual(build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, inst, P).reason, "NOTIONAL_BELOW_MIN")

    def test_max_qty_caps(self):
        inst = replace(INST, max_qty=D("0.5"))
        plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, inst, P)
        self.assertLessEqual(plan.quantity, D("0.5"))

    def test_position_notional_cap_reduces_risk_not_increases(self):
        plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_900.0, 10_000.0, INST, P)
        self.assertLessEqual(plan.notional, P.max_position_notional_x * 10_000.0 + 1e-6)
        self.assertLessEqual(plan.est_risk, 100.0)

    def test_unknown_inputs_block(self):
        for eq, e, s in ((float("nan"), 1.0, 0.9), (0.0, 1.0, 0.9), (100.0, float("inf"), 0.9), (100.0, 1.0, None)):
            self.assertEqual(build_plan("BTCUSDT", "LONG", e, s, eq, INST, P).reason, "RISK_NOT_ESTIMABLE")
        self.assertEqual(build_plan("BTCUSDT", "LONG", 1.0, 0.9, 100.0, None, P).reason, "INSTRUMENT_RULES_UNAVAILABLE")
        self.assertEqual(build_plan("BTCUSDT", "LONG", 1.0, 0.9, 100.0, replace(INST, tick_size=None), P).reason,
                         "INSTRUMENT_RULES_UNAVAILABLE")

    def test_params_cap_risk_at_one_percent(self):
        with self.assertRaises(RiskError):
            RiskParams(risk_per_trade=0.02)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.rm = RiskManager(P)
        self.plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, INST, P)

    def chk(self, plan=None, eq=10_000.0, margin=10_000.0, now=NOW):
        return self.rm.check_entry(plan or self.plan, eq, margin, now)

    def test_ok(self):
        self.assertIsNone(self.chk())

    def test_duplicate_position(self):
        self.rm.record_open("BTCUSDT", 1000.0)
        self.assertEqual(self.chk().reason, "DUPLICATE_POSITION")

    def test_max_positions(self):
        for s in ("A", "B", "C"):
            self.rm.record_open(s, 100.0)
        self.assertEqual(self.chk().reason, "MAX_POSITIONS")

    def test_exposure_limit(self):
        self.rm.record_open("ETHUSDT", 29_000.0)
        self.assertEqual(self.chk().reason, "EXPOSURE_LIMIT")

    def test_margin(self):
        self.assertEqual(self.chk(margin=1.0).reason, "INSUFFICIENT_MARGIN")

    def test_unknown_equity_blocks(self):
        self.assertEqual(self.chk(eq=float("nan")).reason, "RISK_NOT_ESTIMABLE")

    def test_daily_loss_limit_and_next_day_reset(self):
        self.chk()
        self.rm.record_close("X", -310.0, NOW)
        self.assertEqual(self.chk().reason, "DAILY_LOSS_LIMIT")
        self.assertIsNone(self.chk(now=NOW + 86_400_000))

    def test_pause_after_three_losses_and_win_resets(self):
        self.chk()
        for _ in range(2):
            self.rm.record_close("X", -10.0, NOW)
        self.rm.record_close("X", 20.0, NOW)
        self.assertEqual(self.rm.s.consecutive_losses, 0)
        for _ in range(3):
            self.rm.record_close("X", -10.0, NOW)
        self.assertEqual(self.chk().reason, "PAUSED_CONSECUTIVE_LOSSES")
        self.assertIsNone(self.chk(now=NOW + P.pause_duration_ms + 1))

    def test_no_size_increase_after_loss(self):
        a = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, INST, P)
        self.rm.record_close("X", -50.0, NOW)
        b = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 9_950.0, INST, P)
        self.assertLessEqual(b.quantity, a.quantity)

    def test_snapshot_restore(self):
        self.rm.record_open("ETHUSDT", 5.0); self.rm.record_close("X", -5.0, NOW)
        rm2 = RiskManager(P); rm2.restore(self.rm.snapshot())
        self.assertEqual(rm2.snapshot(), self.rm.snapshot())


if __name__ == "__main__":
    unittest.main()
