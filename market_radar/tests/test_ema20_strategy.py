import unittest
from dataclasses import replace

from market_radar.quant import indicators as ind
from market_radar.strategies.ema20_retest import (Ema20Params, Ema20RetestStrategy, LONG, ParamsError, SHORT, State)

from .ema20_fixtures import S, from_closes, long_setup, mk, short_setup

P = Ema20Params(min_slope_per_bar=0.0)  # los casos estructurales no dependen de la pendiente; ver pruebas de EMA horizontal


class Harness:
    def __init__(self, params=P):
        self.events = []
        self.st = Ema20RetestStrategy(params, self.events.append)
        self.signals = []
        self.n = 0

    def feed(self, c, now_ms=None):
        s = self.st.on_candle(c, now_ms)
        if s:
            self.signals.append(s)
        self.n = c.open_time_ms // S + 1
        return s

    def feed_all(self, cs, now_ms=None):
        for c in cs:
            self.feed(c, now_ms)

    @property
    def eng(self):
        return self.st.engine("BTCUSDT")

    def kinds(self):
        return [e.kind for e in self.events]


def rising_after_break(h, direction=LONG, bars=7):
    """Velas que se alejan de la EMA a favor de la dirección (para que la pendiente se recupere)."""
    last = h.eng._candles[-1].close
    step = 1.0 if direction == LONG else -1.0
    for k in range(bars):
        c = last + step * (k + 1)
        h.feed(mk(h.n, c - step, max(c, c - step) + .05, min(c, c - step) - .05, c))


def retest(h, direction=LONG, pen=0.2, rejection=True):
    e = h.eng.ema
    if direction == LONG:
        o, l = e + 0.4, e - pen
        c = o + 0.4 if rejection else o - 0.1
        return mk(h.n, o, c + .3, l, c)
    o, hi = e - 0.4, e + pen
    c = o - 0.4 if rejection else o + 0.1
    return mk(h.n, o, hi, c - .3, c)


class CrossTests(unittest.TestCase):
    def test_bullish_cross_activates_waiting_long(self):
        h = Harness(); h.feed_all(long_setup())
        self.assertEqual(h.eng.state, State.WAITING_RETEST_LONG)
        self.assertIn("BREAKOUT", h.kinds())

    def test_bearish_cross_activates_waiting_short(self):
        h = Harness(); h.feed_all(short_setup())
        self.assertEqual(h.eng.state, State.WAITING_RETEST_SHORT)

    def test_no_breakout_without_prior_opposite_side(self):
        h = Harness(); h.feed_all(from_closes([100 + 0.3 * i for i in range(80)]))
        self.assertEqual(h.eng.state, State.IDLE)
        self.assertNotIn("BREAKOUT", h.kinds())

    def test_ema_matches_reference(self):
        cs = long_setup(); h = Harness(); h.feed_all(cs)
        self.assertAlmostEqual(h.eng.ema, ind.ema([c.close for c in cs], 20)[-1], places=9)
        self.assertAlmostEqual(h.eng.atr, ind.atr([c.high for c in cs], [c.low for c in cs], [c.close for c in cs], 14)[-1], places=9)


class RetestTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def _ready(self, side):
        self.h.feed_all(long_setup() if side == LONG else short_setup())
        rising_after_break(self.h, side)

    def test_valid_retest_long(self):
        self._ready(LONG)
        sig = self.h.feed(retest(self.h, LONG), now_ms=self.h.n * S)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.direction, LONG)
        self.assertLess(sig.stop_price, sig.retest_price)          # stop detrás del extremo del retesteo
        self.assertAlmostEqual(sig.retest_price - sig.stop_price, P.sl_atr_buffer * sig.atr)
        self.assertGreater(sig.confirm_price, sig.ema)
        self.assertEqual(self.h.eng.state, State.IDLE)

    def test_valid_retest_short(self):
        self._ready(SHORT)
        sig = self.h.feed(retest(self.h, SHORT), now_ms=self.h.n * S)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.direction, SHORT)
        self.assertGreater(sig.stop_price, sig.retest_price)
        self.assertLess(sig.confirm_price, sig.ema)

    def test_failed_retest_close_below_ema_invalidates(self):
        self._ready(LONG)
        e = self.h.eng.ema
        sig = self.h.feed(mk(self.h.n, e + .3, e + .4, e - 1, e - 0.5))
        self.assertIsNone(sig)
        self.assertIn("INVALIDATED", self.h.kinds())
        # el mismo cierre es una ruptura SHORT legítima (venía por encima): la espera LONG no sobrevive
        self.assertEqual(self.h.eng.state, State.WAITING_RETEST_SHORT)

    def test_no_rejection_candle_keeps_waiting(self):
        self._ready(LONG)
        self.assertIsNone(self.h.feed(retest(self.h, LONG, rejection=False)))
        self.assertEqual(self.h.eng.state, State.WAITING_RETEST_LONG)

    def test_excessive_penetration_is_not_a_slight_touch(self):
        self._ready(LONG)
        atr = self.h.eng.atr
        c = retest(self.h, LONG, pen=P.max_penetration_atr * atr + 0.5)
        self.assertIsNone(self.h.feed(c))

    def test_no_touch_no_signal(self):
        self._ready(LONG)
        e = self.h.eng.ema
        self.assertIsNone(self.h.feed(mk(self.h.n, e + 3, e + 4, e + 2.5, e + 3.5)))

    def test_expired_after_max_wait(self):
        h = Harness(); h.feed_all(long_setup())
        for k in range(P.max_wait_candles):          # 10 velas alejándose sin retestear
            c = h.eng._candles[-1].close + 1
            h.feed(mk(h.n, c - 1, c + .05, c - 1.05, c))
        self.assertEqual(h.eng.state, State.WAITING_RETEST_LONG)
        # la vela 11 ya no puede confirmar aunque sea un retesteo perfecto
        self.assertIsNone(h.feed(retest(h, LONG), now_ms=h.n * S))
        self.assertIn("EXPIRED", h.kinds())
        self.assertEqual(h.eng.state, State.IDLE)

    def test_confirmation_allowed_on_last_candle_of_window(self):
        h = Harness(); h.feed_all(long_setup())
        for k in range(P.max_wait_candles - 1):
            c = h.eng._candles[-1].close + 1
            h.feed(mk(h.n, c - 1, c + .05, c - 1.05, c))
        self.assertIsNotNone(h.feed(retest(h, LONG), now_ms=h.n * S))

    def test_single_entry_per_breakout(self):
        self._ready(LONG)
        self.assertIsNotNone(self.h.feed(retest(self.h, LONG), now_ms=self.h.n * S))
        self.assertIsNone(self.h.feed(retest(self.h, LONG), now_ms=self.h.n * S))
        self.assertEqual(len(self.h.signals), 1)


class DataQualityTests(unittest.TestCase):
    def _flat_then_break(self):
        base = [100.0 + (0.02 if i % 2 else -0.02) for i in range(60)]
        return from_closes(base + [99.7, 99.6, 99.65, 100.3])

    def test_horizontal_ema_blocks_entry(self):
        h = Harness(Ema20Params())               # pendiente mínima por defecto
        h.feed_all(self._flat_then_break())
        self.assertEqual(h.eng.state, State.WAITING_RETEST_LONG)
        e = h.eng.ema
        sig = h.feed(mk(h.n, e + .1, e + .3, e - .02, e + .2), now_ms=h.n * S)
        self.assertIsNone(sig)
        self.assertIn("WEAK_SLOPE", h.kinds())

    def test_incomplete_candle_ignored(self):
        h = Harness(); cs = long_setup(); h.feed_all(cs[:-1])
        before = h.eng.snapshot()
        h.feed(replace(cs[-1], closed=False))
        self.assertEqual(h.eng.snapshot(), before)
        self.assertIn("IGNORED_OPEN_CANDLE", h.kinds())

    def test_stale_signal_suppressed(self):
        h = Harness(); h.feed_all(long_setup()); rising_after_break(h, LONG)
        c = retest(h, LONG)
        sig = h.feed(c, now_ms=c.close_time_ms + P.max_signal_age_ms + 1)
        self.assertIsNone(sig)
        self.assertIn("STALE_SIGNAL", h.kinds())

    def test_duplicate_candle_does_not_duplicate_signal(self):
        h = Harness(); h.feed_all(long_setup()); rising_after_break(h, LONG)
        c = retest(h, LONG)
        self.assertIsNotNone(h.feed(c, now_ms=h.n * S))
        self.assertIsNone(h.feed(c, now_ms=h.n * S))
        self.assertIn("IGNORED_DUPLICATE", h.kinds())

    def test_replay_after_restart_yields_same_signal_id(self):
        h1 = Harness(); cs = long_setup(); h1.feed_all(cs); rising_after_break(h1, LONG)
        c = retest(h1, LONG); s1 = h1.feed(c, now_ms=h1.n * S)
        history = list(h1.eng._candles)               # lo que recuperaría REST tras reiniciar
        h2 = Harness(); sig2 = None
        for x in history:
            sig2 = h2.feed(x, now_ms=x.close_time_ms + 1) or sig2
        self.assertEqual(sig2.signal_id, s1.signal_id)

    def test_restart_mid_signal_restores_waiting_state(self):
        h1 = Harness(); h1.feed_all(long_setup())
        h2 = Harness(); h2.feed_all(list(h1.eng._candles))
        self.assertEqual(h2.eng.snapshot(), h1.eng.snapshot())

    def test_gap_discards_waiting_state(self):
        h = Harness(); h.feed_all(long_setup())
        h.feed(mk(h.n + 3, 116, 117, 115, 116.5))
        self.assertIn("DATA_GAP", h.kinds())
        self.assertEqual(h.eng.state, State.NEEDS_WARMUP)

    def test_insufficient_history_no_signal(self):
        h = Harness(); h.feed_all(long_setup()[:30])
        self.assertEqual(h.eng.state, State.IDLE)
        self.assertEqual(h.signals, [])

    def test_invalid_params_rejected(self):
        for kw in ({"rr": 0}, {"max_wait_candles": 0}, {"min_slope_per_bar": -1}, {"interval": "7m"}, {"min_candles": 10}):
            with self.assertRaises((ParamsError, ValueError)):
                Ema20Params(**kw)


if __name__ == "__main__":
    unittest.main()
