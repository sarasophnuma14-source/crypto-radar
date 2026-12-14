"""Pruebas de EMA20 RETEST — CORE (radar/ema20/retest.py): los 20 casos de la especificación. Datos sintéticos.
python3 tests/test_ema20_retest.py -v"""
import copy, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from radar.ema20 import retest as R  # noqa: E402

T0 = 1_700_000_100_000 - (1_700_000_100_000 % R.BAR_MS)
K = 2.0 / (R.EMA_N + 1)


class Feed:
    """Construye velas a partir del estado del motor (para controlar EMA y ATR) y las guarda para reproducirlas."""
    def __init__(self, sym="BTCUSDT"):
        self.eng = R.Engine(sym); self.candles = []; self.events = []

    def bar(self, o, h, l, c, now_ms=None, **kw):
        cd = {"t": T0 + len(self.candles) * R.BAR_MS, "o": o, "h": h, "l": l, "c": c, "v": 1.0, **kw}
        self.candles.append(cd)
        ev = self.eng.process(cd, now_ms=now_ms)
        self.events += ev
        return ev

    def next_ema(self, c):
        return c * K + self.eng.ema * (1 - K)

    def warm_down(self, n=70, p0=100.0, step=0.01):
        for i in range(n):
            c = p0 - step * i
            self.bar(c + step, c + step + 0.005, c - 0.005, c)

    def breakout_up(self):
        c = self.eng.ema + 0.5
        o = self.candles[-1]["c"]
        return self.bar(o, c, o - 0.005, c)

    def up(self, n=3, d=0.3):
        for _ in range(n):
            o = self.candles[-1]["c"]; c = o + d
            self.bar(o, c, o, c)

    def retest_long(self, pen=1e-6, bullish=True, now_ms=None):
        c = self.eng.ema + 0.6
        e = self.next_ema(c)
        o = c - 0.1 if bullish else c + 0.1
        return self.bar(o, max(o, c), e - pen, c, now_ms=now_ms)


def names(ev):
    return [e["event"] for e in ev]


def mirror(candles, axis=200.0):
    out = []
    for cd in candles:
        m = dict(cd); m["o"], m["c"] = axis - cd["o"], axis - cd["c"]
        m["h"], m["l"] = axis - cd["l"], axis - cd["h"]; out.append(m)
    return out


def long_setup():
    f = Feed(); f.warm_down(); f.breakout_up(); f.up(); return f


def short_events():
    f = long_setup(); f.retest_long(); f.bar(f.candles[-1]["c"], f.candles[-1]["c"] + 0.1, f.candles[-1]["c"] - 0.1, f.candles[-1]["c"])
    eng = R.Engine("BTCUSDT"); ev = []
    for cd in mirror(f.candles):
        ev += eng.process(cd)
    return eng, ev


class T(unittest.TestCase):
    # 1
    def test_breakout_long(self):
        f = Feed(); f.warm_down(); ev = f.breakout_up()
        self.assertEqual(names(ev), ["BREAKOUT"]); self.assertEqual(ev[0]["direction"], "LONG")
        self.assertEqual(f.eng.state, R.WAIT_L)

    # 2
    def test_breakout_short(self):
        _, ev = short_events()
        b = [e for e in ev if e["event"] == "BREAKOUT"]
        self.assertEqual(len(b), 1); self.assertEqual(b[0]["direction"], "SHORT")

    # 3
    def test_invalid_prior_context(self):
        f = Feed()
        for i in range(57):
            c = 100 - 0.01 * i; f.bar(c + 0.01, c + 0.015, c - 0.005, c)
        c = f.eng.ema + 0.2; f.bar(c, c + 0.01, c - 0.01, c)          # cierre sobre la EMA dentro del contexto
        for _ in range(2):
            c = f.eng.ema - 0.2; f.bar(c, c + 0.01, c - 0.01, c)
        self.assertEqual(f.eng.state, R.IDLE)
        self.assertEqual(list(f.eng.side_hist), [1, -1, -1])
        ev = f.breakout_up()
        self.assertNotIn("BREAKOUT", names(ev))

    # 4
    def test_retest_long_confirms(self):
        f = long_setup(); ev = f.retest_long()
        self.assertEqual(names(ev), ["CONFIRMED"]); self.assertEqual(ev[0]["direction"], "LONG")
        cd = f.candles[-1]
        self.assertAlmostEqual(ev[0]["stop_loss"], cd["l"] - 0.25 * f.eng.atr)   # extremo de la vela de retesteo
        self.assertEqual(f.eng.state, R.IDLE)

    # 5
    def test_retest_short_confirms(self):
        eng, ev = short_events()
        c = [e for e in ev if e["event"] == "CONFIRMED"]
        self.assertEqual(len(c), 1); self.assertEqual(c[0]["direction"], "SHORT")

    # 6
    def test_penetration_too_deep(self):
        f = long_setup()
        c = f.eng.ema + 0.6; e = f.next_ema(c)
        ev = f.bar(c - 0.1, c, e - 0.5, c)
        self.assertGreater(f.eng.ema - f.candles[-1]["l"], 0.5 * f.eng.atr)
        self.assertNotIn("CONFIRMED", names(ev)); self.assertEqual(f.eng.state, R.WAIT_L)

    # 7
    def test_wrong_rejection(self):
        f = long_setup(); ev = f.retest_long(bullish=False)
        self.assertEqual(ev, []); self.assertEqual(f.eng.state, R.WAIT_L)

    # 8
    def test_weak_slope(self):
        f = Feed(); f.warm_down(step=0.05)
        o = f.candles[-1]["c"]; c = f.eng.ema + 0.02; f.bar(o, c, o, c)       # ruptura pequeña
        self.assertEqual(f.eng.state, R.WAIT_L)
        c = f.eng.ema + 0.03; e = f.next_ema(c)
        ev = f.bar(c - 0.01, c, e - 1e-6, c)
        self.assertLess(f.eng.slope(), R.SLOPE_MIN)
        self.assertEqual(names(ev), ["WEAK_SLOPE"]); self.assertEqual(f.eng.state, R.WAIT_L)

    # 9
    def test_invalidation_by_close(self):
        f = long_setup(); c = f.eng.ema - 0.2
        ev = f.bar(c + 0.1, c + 0.1, c - 0.01, c)
        self.assertEqual(names(ev), ["INVALIDATED"]); self.assertEqual(f.eng.state, R.IDLE)

    # 10
    def test_expiry(self):
        f = Feed(); f.warm_down(); f.breakout_up(); f.up(10)
        self.assertEqual(f.eng.state, R.WAIT_L)
        f.up(1)
        self.assertEqual(f.events[-1]["event"], "EXPIRED"); self.assertEqual(f.eng.state, R.IDLE)

    # 11
    def test_open_candle_ignored(self):
        f = long_setup(); n = f.eng.n
        ev = f.bar(100, 101, 99, 100.5, closed=False)
        self.assertEqual(names(ev), ["IGNORED_OPEN_CANDLE"]); self.assertEqual(f.eng.n, n)

    # 12
    def test_duplicate_candle(self):
        f = long_setup(); n = f.eng.n
        ev = f.eng.process(dict(f.candles[-1]))
        self.assertEqual(names(ev), ["IGNORED_DUPLICATE"]); self.assertEqual(f.eng.n, n)

    # 13
    def test_data_gap(self):
        f = long_setup()
        cd = dict(f.candles[-1]); cd["t"] += 5 * R.BAR_MS
        ev = f.eng.process(cd)
        self.assertEqual(ev[0]["event"], "DATA_GAP"); self.assertTrue(ev[0]["wait_dropped"])
        self.assertEqual(f.eng.state, R.WARMUP); self.assertIsNone(f.eng.wait); self.assertEqual(f.eng.n, 1)

    # 14
    def test_insufficient_warmup(self):
        f = Feed(); f.warm_down(n=58)
        self.assertEqual(f.eng.state, R.WARMUP)
        o = f.candles[-1]["c"]; c = o + 1.0
        ev = f.bar(o, c, o, c)
        self.assertNotIn("BREAKOUT", names(ev)); self.assertEqual(f.eng.state, R.WARMUP)

    # 15
    def test_stale_signal(self):
        f = long_setup()
        t = T0 + len(f.candles) * R.BAR_MS
        ev = f.retest_long(now_ms=t + R.BAR_MS - 1 + 270_001)
        self.assertEqual(names(ev), ["STALE_SIGNAL"]); self.assertEqual(f.eng.signals, {})
        self.assertEqual(f.eng.state, R.IDLE)

    # 16
    def test_long_stop_wrong_side(self):
        self.assertIsNone(R.make_plan("LONG", 100.0, 100.5))
        f = long_setup(); f.retest_long(); sid = f.eng.pending
        sl = f.eng.signals[sid]["stop_loss"]
        f.bar(sl - 0.05, sl, sl - 0.1, sl - 0.05)                    # abre por debajo del SL
        self.assertEqual(f.eng.signals[sid]["status"], "REJECTED_PLAN")

    # 17
    def test_short_stop_wrong_side(self):
        self.assertIsNone(R.make_plan("SHORT", 100.0, 99.5))
        self.assertIsNotNone(R.make_plan("SHORT", 100.0, 100.5))

    # 18
    def test_take_profit_2r_long(self):
        self.assertAlmostEqual(R.make_plan("LONG", 100.0, 98.0)["take_profit"], 104.0)
        f = long_setup(); f.retest_long(); sid = f.eng.pending
        o = f.candles[-1]["c"]; f.bar(o, o + 0.05, o - 0.05, o)
        s = f.eng.signals[sid]
        self.assertAlmostEqual(s["take_profit"], s["entry_reference"] + 2 * (s["entry_reference"] - s["stop_loss"]))
        self.assertIn('"orders_sent": false', f.eng.alert_json(sid))

    # 19
    def test_take_profit_2r_short(self):
        self.assertAlmostEqual(R.make_plan("SHORT", 100.0, 102.0)["take_profit"], 96.0)
        eng, _ = short_events()
        s = next(iter(eng.signals.values()))
        self.assertEqual(s["direction"], "SHORT")
        self.assertAlmostEqual(s["take_profit"], s["entry_reference"] - 2 * (s["stop_loss"] - s["entry_reference"]))

    # 20
    def test_no_duplicate_signals(self):
        f = long_setup(); f.retest_long()
        before = dict(f.eng.signals)
        for cd in f.candles:                                         # se reenvían todas las velas
            self.assertEqual(names(f.eng.process(dict(cd))), ["IGNORED_DUPLICATE"])
        self.assertEqual(f.eng.signals, before); self.assertEqual(len(before), 1)
        sid = next(iter(before)); self.assertTrue(sid.startswith("BTCUSDT:LONG:"))


class TPlus(unittest.TestCase):
    """EMA20 RETEST PLUS (fuera de CORE)."""
    def test_configs_and_resample(self):
        from radar.ema20 import retest_plus as P
        self.assertEqual(len(P.configs()), P.N_VARIANTS)
        self.assertEqual(len({P.cfg_id(p) for p in P.configs()}), 48)
        t0 = T0 - T0 % (15 * 60_000)
        b = {"sym": "X", "t": [t0 + i * R.BAR_MS for i in range(10)], "o": list(range(1, 11)),
             "h": [x + 0.5 for x in range(1, 11)], "l": [x - 0.5 for x in range(1, 11)], "c": [x + 0.1 for x in range(1, 11)]}
        r = P.resample(b, 15)
        self.assertEqual(r["t"], [t0, t0 + 15 * 60_000])
        self.assertEqual((r["o"][0], r["h"][0], r["l"][0], r["c"][0]), (1, 5.5, 0.5, 5.1))

    def test_long_only_filter(self):
        from radar.ema20 import retest_plus as P
        eng = P.EnginePlus("X", {"tf": "15m", "lados": "long", "tendencia": "ninguna", "sl_buf": 1.0, "rr": 3.0})
        self.assertFalse(eng.accept("SHORT", 100)); self.assertTrue(eng.accept("LONG", 100))
        eng = P.EnginePlus("X", {"tf": "1h", "lados": "ambos", "tendencia": "ema200", "sl_buf": 1.0, "rr": 3.0})
        eng.e200 = 100
        self.assertTrue(eng.accept("LONG", 101)); self.assertFalse(eng.accept("LONG", 99))
        self.assertTrue(eng.accept("SHORT", 99)); self.assertEqual(eng.rr, 3.0)


if __name__ == "__main__":
    unittest.main()
