"""Demostración numérica del dimensionamiento (Objetivo 3). Los valores esperados están calculados A MANO y,
además, se recalculan con Fraction (aritmética exacta) independiente del código bajo prueba."""
import random
import unittest
from decimal import Decimal as D
from fractions import Fraction as F

from market_radar.domain.models import Instrument, Universe
from market_radar.risk.manager import RiskManager, RiskParams, SizingPlan, build_plan

DAY = 86_400_000


def inst(tick="0.01", step="0.001", min_qty="0.001", min_notional="5", max_qty="100000"):
    return Instrument("XUSDT", "XUSDT", "PERPETUAL", "TRADING", "X", "USDT", "USDT", 2, 3, D(tick), D(step), D(min_qty), D(max_qty),
                      D(min_notional), None, None, None, Universe.CRYPTO_PERP)


P = RiskParams()          # 1 %, fee 5 bps, slippage 2 bps, 2R
FEE, SLIP = F(5, 10_000), F(2, 10_000)


def exact_unit_loss(entry, stop, long=True):
    entry, stop = F(str(entry)), F(str(stop))
    e = entry * (1 + SLIP) if long else entry * (1 - SLIP)
    s = stop * (1 - SLIP) if long else stop * (1 + SLIP)
    return abs(e - s) + FEE * (e + s)


class WorkedExamples(unittest.TestCase):
    def test_long_100_stop_98_equity_10000(self):
        # e_eff = 100.02 ; s_eff = 97.9804 ; pérdida unitaria = 2.0396 + 0.0005*198.0004 = 2.1386002
        # qty = floor(100 / 2.1386002 = 46.7595.., 0.001) = 46.759 ; riesgo = 46.759*2.1386002 = 99.99881
        pl = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(), P)
        self.assertIsInstance(pl, SizingPlan)
        self.assertEqual(pl.entry_effective, D("100.02"))
        self.assertEqual(pl.quantity, D("46.759"))
        self.assertAlmostEqual(pl.est_risk, 99.99881, places=4)
        self.assertLessEqual(pl.est_risk, 100.0)
        self.assertEqual(pl.stop_price, D("98.00"))
        # 2R desde el riesgo efectivo: 100.02 + 2*(100.02-98) = 104.06
        self.assertEqual(pl.take_profit, D("104.06"))

    def test_short_100_stop_102(self):
        # e_eff = 99.98 ; s_eff = 102.0204 ; pérdida unitaria = 2.0404 + 0.0005*202.0004 = 2.1414002 ; qty = floor(46.6985..) = 46.698
        pl = build_plan("X", "SHORT", 100.0, 102.0, 10_000.0, inst(), P)
        self.assertEqual(pl.entry_effective, D("99.98"))
        self.assertEqual(pl.quantity, D("46.698"))
        self.assertLessEqual(pl.est_risk, 100.0)
        self.assertEqual(pl.take_profit, D("95.94"))       # 99.98 - 2*(102-99.98)

    def test_loss_at_stop_never_exceeds_one_percent_independent_simulation(self):
        """Simula el stop con deslizamiento adverso y comisiones por separado del código de dimensionamiento."""
        for long, entry, stop in ((True, 100.0, 98.0), (False, 100.0, 102.0), (True, 27_345.5, 27_100.0), (False, 0.4321, 0.4402)):
            pl = build_plan("X", "LONG" if long else "SHORT", entry, stop, 10_000.0, inst(tick="0.0001"), P)
            q = F(str(pl.quantity))
            e = F(str(entry)) * (1 + SLIP) if long else F(str(entry)) * (1 - SLIP)
            s = F(str(pl.stop_price)) * (1 - SLIP) if long else F(str(pl.stop_price)) * (1 + SLIP)
            gross = (s - e) * q if long else (e - s) * q
            fees = FEE * q * (e + s)
            loss = -(gross - fees)
            self.assertLessEqual(float(loss), 100.0 + 1e-9, (long, entry))
            self.assertGreater(float(loss), 100.0 - float(exact_unit_loss(entry, pl.stop_price, long) * F(str(inst().step_size))) * 1.01 - 1e-6)


class PropertySweep(unittest.TestCase):
    def test_random_sweep_risk_never_exceeds_budget_and_is_tight(self):
        rng = random.Random(42)
        checked = 0
        for _ in range(1500):
            long = rng.random() < 0.5
            entry = round(rng.uniform(0.5, 60_000), 2)
            dist = entry * rng.uniform(0.002, 0.04)
            stop = round(entry - dist if long else entry + dist, 2)
            eq = rng.choice((500.0, 2_000.0, 10_000.0, 250_000.0))
            step = rng.choice(("0.001", "0.01", "1"))
            pl = build_plan("X", "LONG" if long else "SHORT", entry, stop, eq, inst(step=step, min_qty=step, min_notional="5"), P)
            if not isinstance(pl, SizingPlan):
                continue
            checked += 1
            ul = exact_unit_loss(entry, pl.stop_price, long)
            risk = F(str(pl.quantity)) * ul
            self.assertLessEqual(float(risk), eq * 0.01 * (1 + 1e-9))
            self.assertEqual(pl.quantity % D(step), 0, "cantidad múltiplo del step")
            capped = float(pl.notional) > P.max_position_notional_x * eq - entry * float(step)
            if not capped:   # ni infra- ni sobredimensionado más de un step
                self.assertGreater(float(risk), eq * 0.01 - float(ul * F(step)) - 1e-6)
        self.assertGreater(checked, 500)

    def test_tp_is_exactly_two_r_within_one_tick_and_stop_never_closer(self):
        rng = random.Random(7)
        for _ in range(500):
            long = rng.random() < 0.5
            entry = round(rng.uniform(1, 5000), 2)
            raw_stop = entry * (0.98 if long else 1.02) + rng.uniform(-0.003, 0.003)
            pl = build_plan("X", "LONG" if long else "SHORT", entry, raw_stop, 10_000.0, inst(tick="0.05"), P)
            if not isinstance(pl, SizingPlan):
                continue
            r = abs(pl.entry_effective - pl.stop_price)
            self.assertEqual(r, D(str(pl.r_distance)))
            tp_dist = abs(pl.take_profit - pl.entry_effective)
            self.assertLess(abs(tp_dist - 2 * r), D("0.05"))
            self.assertGreaterEqual(tp_dist, 2 * r)                          # redondeo nunca acorta el objetivo
            self.assertEqual(pl.stop_price % D("0.05"), 0)
            # el stop redondeado nunca queda más cerca del precio que el calculado
            self.assertTrue(pl.stop_price <= D(str(raw_stop)) if long else pl.stop_price >= D(str(raw_stop)))

    def test_net_two_r_after_costs_is_below_gross_two_r_by_exact_cost(self):
        pl = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(), P)
        q, e, tp = F(str(pl.quantity)), F(str(pl.entry_effective)), F(str(pl.take_profit))
        tp_fill = tp * (1 - SLIP)
        net = (tp_fill - e) * q - FEE * q * (e + tp_fill)
        gross_2r = 2 * float(q * (e - F(str(pl.stop_price))))
        self.assertLess(float(net), gross_2r)
        self.assertGreater(float(net), 0)
        self.assertAlmostEqual(float(net) / pl.est_risk, 1.9, delta=0.12)       # ~1.9R neto, no 2R


class RoundingAndLimits(unittest.TestCase):
    def test_quantity_never_rounds_up(self):
        # 100/2.1386002 = 46.7595...: con step 1 -> 46 (no 47); con step 0.1 -> 46.7 (no 46.8)
        self.assertEqual(build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(step="1", min_qty="1"), P).quantity, D("46"))
        self.assertEqual(build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(step="0.1", min_qty="0.1"), P).quantity, D("46.7"))

    def test_below_min_qty_and_min_notional_rejected_not_rounded_up(self):
        r = build_plan("X", "LONG", 100.0, 98.0, 100.0, inst(min_qty="1"), P)         # budget 1 -> qty 0.467
        self.assertEqual(r.reason, "QTY_BELOW_MIN")
        r = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(min_notional="10000"), P)
        self.assertEqual(r.reason, "NOTIONAL_BELOW_MIN")

    def test_max_qty_and_position_notional_cap_reduce_risk_never_increase(self):
        pl = build_plan("X", "LONG", 100.0, 99.9, 10_000.0, inst(), P)     # stop muy cercano -> cantidad enorme -> tope de nocional
        self.assertLessEqual(pl.notional, P.max_position_notional_x * 10_000.0 + 1e-6)
        self.assertLess(pl.est_risk, 100.0)
        pl2 = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(max_qty="10"), P)
        self.assertEqual(pl2.quantity, D("10"))
        self.assertLess(pl2.est_risk, 100.0)

    def test_unestimable_inputs_block(self):
        for eq, en, st in ((0, 100, 98), (-1, 100, 98), (float("nan"), 100, 98), (1e4, float("inf"), 98), (1e4, 100, 0), (1e4, 100, 100)):
            self.assertIsInstance(build_plan("X", "LONG", en, st, eq, inst(), P), type(build_plan("X", "LONG", 100, 100, 1e4, inst(), P)), (eq, en, st))
        self.assertEqual(build_plan("X", "LONG", 100.0, 98.0, 10_000.0, None, P).reason, "INSTRUMENT_RULES_UNAVAILABLE")

    def test_risk_param_cannot_exceed_one_percent(self):
        from market_radar.risk.manager import RiskError
        with self.assertRaises(RiskError):
            RiskParams(risk_per_trade=0.011)


class PortfolioLimits(unittest.TestCase):
    def plan(self, sym="X", entry=100.0, stop=98.0, eq=10_000.0):
        return build_plan(sym, "LONG", entry, stop, eq, inst(), P)

    def test_cumulative_exposure_limit_exact_boundary(self):
        rm = RiskManager(RiskParams(max_total_notional_x=1.0, max_position_notional_x=1.0, max_open_positions=10))
        a = build_plan("A", "LONG", 100.0, 99.95, 10_000.0, inst(), rm.p)    # cap por posición: nocional = 10_000
        self.assertAlmostEqual(a.notional, 10_000.0, delta=1.0)
        self.assertIsNone(rm.check_entry(a, 10_000.0, 10_000.0, 0))
        rm.record_open("A", a.notional)
        b = build_plan("B", "LONG", 100.0, 99.95, 10_000.0, inst(), rm.p)
        self.assertEqual(rm.check_entry(b, 10_000.0, 10_000.0, 0).reason, "EXPOSURE_LIMIT")

    def test_max_simultaneous_positions_and_duplicate(self):
        rm = RiskManager(RiskParams(max_open_positions=2))
        for s in ("A", "B"):
            self.assertIsNone(rm.check_entry(self.plan(s), 10_000.0, 10_000.0, 0))
            rm.record_open(s, 1000.0)
        self.assertEqual(rm.check_entry(self.plan("C"), 10_000.0, 10_000.0, 0).reason, "MAX_POSITIONS")
        self.assertEqual(rm.check_entry(self.plan("A"), 10_000.0, 10_000.0, 0).reason, "DUPLICATE_POSITION")
        rm.record_close("A", 50.0, 1)
        self.assertIsNone(rm.check_entry(self.plan("C"), 10_000.0, 10_000.0, 2))

    def test_daily_loss_limit_boundary_and_next_day_reset(self):
        rm = RiskManager()        # 3 % de 10 000 = 300
        self.assertIsNone(rm.check_entry(self.plan(), 10_000.0, 10_000.0, 1000))
        rm.record_close("Z", -100.0, 1000); rm.record_close("Y", +10.0, 1001); rm.record_close("W", -100.0, 1002)
        self.assertIsNone(rm.check_entry(self.plan(), 9_810.0, 9_810.0, 1003))          # -190: aún permitido
        rm.record_close("V", -110.0, 1004)                                               # -300 exacto
        self.assertEqual(rm.check_entry(self.plan(), 9_700.0, 9_700.0, 1005).reason, "DAILY_LOSS_LIMIT")
        rm.s.consecutive_losses, rm.s.paused_until_ms = 0, 0
        self.assertIsNone(rm.check_entry(self.plan(), 9_700.0, 9_700.0, DAY + 5))        # nuevo día UTC: contador diario reiniciado

    def test_three_consecutive_losses_pause_and_win_resets_counter(self):
        rm = RiskManager(RiskParams(max_daily_loss_pct=0.5))
        rm.record_close("A", -1, 0); rm.record_close("B", -1, 1); rm.record_close("C", +1, 2)
        self.assertEqual(rm.s.consecutive_losses, 0)
        for i, s in enumerate("DEF"):
            rm.record_close(s, -1, 10 + i)
        self.assertEqual(rm.check_entry(self.plan(), 10_000.0, 10_000.0, 20).reason, "PAUSED_CONSECUTIVE_LOSSES")

    def test_insufficient_margin_blocks(self):
        rm = RiskManager()
        pl = self.plan()
        self.assertEqual(rm.check_entry(pl, 10_000.0, pl.margin_required - 0.01, 0).reason, "INSUFFICIENT_MARGIN")
        self.assertEqual(rm.check_entry(pl, 10_000.0, float("nan"), 0).reason, "RISK_NOT_ESTIMABLE")

    def test_leverage_changes_margin_not_risk(self):
        a = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(), RiskParams(leverage=2))
        b = build_plan("X", "LONG", 100.0, 98.0, 10_000.0, inst(), RiskParams(leverage=20))
        self.assertEqual((a.quantity, a.est_risk), (b.quantity, b.est_risk))
        self.assertAlmostEqual(a.margin_required / b.margin_required, 10.0)


if __name__ == "__main__":
    unittest.main()
