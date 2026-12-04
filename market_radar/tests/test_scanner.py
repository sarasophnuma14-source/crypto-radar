import dataclasses
import random
import unittest

from market_radar.connectors.binance.errors import RateLimitError, TransportError
from market_radar.domain.models import Universe
from market_radar.scanner import (ExclusionReason as X, FeedStatus, InstrumentSnapshot, NoTradeReason, Regime,
                                  ScanStatus, ScannerParams, VolatilityHunter)
from market_radar.scanner.params import ParamsError
from market_radar.scanner.metrics import classify_regime, depth_in_band, spread_bps
from market_radar.domain.models import BookLevel, OrderBookSnapshot
from market_radar.tests.scanner_fixtures import IV, NOW, make_candles, make_snapshot, make_universe


def scan_with(bad, now=NOW, **kw):
    """Universo válido de 9 + un instrumento 'bad'; devuelve (reporte, excluido de bad)."""
    snaps = make_universe(9) + [bad]
    r = VolatilityHunter().scan(snaps, now, **kw)
    ex = {e.symbol: e for e in r.excluded}
    return r, ex.get(bad.instrument.symbol)


class ExclusionTests(unittest.TestCase):
    def assertExcluded(self, bad, reason):
        r, e = scan_with(bad)
        self.assertIsNotNone(e, "el instrumento debía excluirse")
        self.assertIn(reason, e.reasons)
        self.assertNotIn(bad.instrument.symbol, [x.symbol for x in r.ranking])
        self.assertEqual(e.verdict, "NO_TRADE")

    def test_valid_universe_ranks_all(self):
        r = VolatilityHunter().scan(make_universe(10), NOW)
        self.assertEqual(r.status, ScanStatus.OK)
        self.assertEqual(len(r.ranking), 10)
        self.assertEqual([x.rank for x in r.ranking], list(range(1, 11)))
        self.assertTrue(all(0 <= x.score <= 1 and x.verdict == "CANDIDATE" for x in r.ranking))

    def test_not_eligible(self):
        self.assertExcluded(make_snapshot("BADUSDT", status="BREAK"), X.NOT_ELIGIBLE_INSTRUMENT)
        self.assertExcluded(make_snapshot("RULEUSDT", rules=False), X.NOT_ELIGIBLE_INSTRUMENT)
        self.assertExcluded(make_snapshot("TFUSDT", universe=Universe.TRADIFI_PERP), X.NOT_ELIGIBLE_INSTRUMENT)

    def test_missing_pieces(self):
        s = make_snapshot("MISSUSDT")
        self.assertExcluded(dataclasses.replace(s, ticker=None), X.MISSING_TICKER)
        self.assertExcluded(dataclasses.replace(s, book=None), X.MISSING_BOOK)
        self.assertExcluded(dataclasses.replace(s, mark=None), X.MISSING_MARK)
        self.assertExcluded(dataclasses.replace(s, depth=None), X.MISSING_DEPTH)
        self.assertExcluded(dataclasses.replace(s, candles=()), X.MISSING_CANDLES)

    def test_collection_error(self):
        self.assertExcluded(dataclasses.replace(make_snapshot("ERRUSDT"), errors=("TransportError",)), X.COLLECTION_ERROR)

    def test_insufficient_history(self):
        s = make_snapshot("SHORTUSDT")
        self.assertExcluded(dataclasses.replace(s, candles=s.candles[-100:]), X.INSUFFICIENT_HISTORY)

    def test_open_candle_is_never_used_as_closed(self):
        s = make_snapshot("OPENUSDT", candle_kwargs={"last_open": True})
        r, e = scan_with(s)
        self.assertIsNone(e)
        item = next(x for x in r.ranking if x.symbol == "OPENUSDT")
        self.assertIn("OPEN_CANDLE_DROPPED", item.flags)
        full = make_snapshot("OPENUSDT")
        # la métrica se calcula con la vela anterior, no con la abierta
        self.assertEqual(item.metrics.last_close, full.candles[-2].close)

    def test_only_open_candles_means_insufficient(self):
        s = make_snapshot("ALLOPEN")
        opened = tuple(dataclasses.replace(c, closed=False) for c in s.candles)
        self.assertExcluded(dataclasses.replace(s, candles=opened), X.INSUFFICIENT_HISTORY)

    def test_invalid_series(self):
        s = make_snapshot("GAPUSDT")
        gap = s.candles[:100] + s.candles[101:]
        self.assertExcluded(dataclasses.replace(s, candles=gap), X.INVALID_CANDLE_SERIES)
        dup = s.candles[:100] + (s.candles[100],) + s.candles[100:]
        self.assertExcluded(dataclasses.replace(s, candles=dup), X.INVALID_CANDLE_SERIES)
        shuf = list(s.candles)
        shuf[10], shuf[11] = shuf[11], shuf[10]
        self.assertExcluded(dataclasses.replace(s, candles=tuple(shuf)), X.INVALID_CANDLE_SERIES)
        bad = dataclasses.replace(s.candles[50], high=s.candles[50].low * 0.5)
        self.assertExcluded(dataclasses.replace(s, candles=s.candles[:50] + (bad,) + s.candles[51:]), X.INVALID_CANDLE_SERIES)
        wrong_iv = tuple(dataclasses.replace(c, interval="5m") for c in s.candles)
        self.assertExcluded(dataclasses.replace(s, candles=wrong_iv), X.INVALID_CANDLE_SERIES)

    def test_stale_candles(self):
        s = make_snapshot("OLDUSDT", candle_kwargs={"now": NOW - 10 * IV})
        self.assertExcluded(s, X.STALE_CANDLES)

    def test_candle_marked_closed_but_in_future(self):
        s = make_snapshot("FUTUSDT", candle_kwargs={"now": NOW + 5 * IV})
        self.assertExcluded(s, X.TIMESTAMP_FUTURE)

    def test_stale_book_mark_depth_ticker(self):
        self.assertExcluded(make_snapshot("SBUSDT", book_age=60_000), X.STALE_BOOK)
        self.assertExcluded(make_snapshot("SMUSDT", mark_age=60_000), X.STALE_MARK)
        self.assertExcluded(make_snapshot("SDUSDT", depth_age=120_000), X.STALE_DEPTH)
        s = make_snapshot("STUSDT")
        self.assertExcluded(dataclasses.replace(s, ticker=dataclasses.replace(s.ticker, close_time_ms=NOW - 600_000)), X.STALE_TICKER)

    def test_future_and_missing_timestamps(self):
        s = make_snapshot("TSUSDT")
        self.assertExcluded(dataclasses.replace(s, book=dataclasses.replace(s.book, time_ms=NOW + 60_000)), X.TIMESTAMP_FUTURE)
        self.assertExcluded(dataclasses.replace(s, book=dataclasses.replace(s.book, time_ms=None)), X.TIMESTAMP_MISSING)
        self.assertExcluded(dataclasses.replace(s, depth=dataclasses.replace(s.depth, event_time_ms=None)), X.TIMESTAMP_MISSING)

    def test_invalid_books(self):
        s = make_snapshot("CRUSDT")
        self.assertExcluded(dataclasses.replace(s, book=dataclasses.replace(s.book, bid=s.book.ask + 1)), X.INVALID_BOOK)
        empty = dataclasses.replace(s.depth, asks=())
        self.assertExcluded(dataclasses.replace(s, depth=empty), X.INVALID_BOOK)

    def test_liquidity_activity_filters(self):
        self.assertExcluded(make_snapshot("LVUSDT", qv24=1e6), X.LOW_QUOTE_VOLUME)
        self.assertExcluded(make_snapshot("WSUSDT", spread_bps=20), X.WIDE_SPREAD)
        self.assertExcluded(make_snapshot("THUSDT", depth_per_level=100), X.THIN_DEPTH)
        s = make_snapshot("LAUSDT")
        quiet = tuple(dataclasses.replace(c, quote_volume=c.quote_volume * (0.01 if i >= len(s.candles) - 4 else 1))
                      for i, c in enumerate(s.candles))
        self.assertExcluded(dataclasses.replace(s, candles=quiet), X.LOW_ACTIVITY)

    def test_funding_and_mark_index(self):
        self.assertExcluded(make_snapshot("FUSDT", funding=0.02), X.EXTREME_FUNDING)
        self.assertExcluded(make_snapshot("MIUSDT", index_dev_bps=500), X.MARK_INDEX_DEVIATION)

    def test_extreme_candle(self):
        self.assertExcluded(make_snapshot("SPKUSDT", candle_kwargs={"spike_last": True}), X.EXTREME_CANDLE)

    def test_missing_oi_and_funding_flagged_not_imputed(self):
        s = make_snapshot("NOOIUSDT", oi=False)
        s = dataclasses.replace(s, mark=dataclasses.replace(s.mark, funding_rate=None))
        r, e = scan_with(s)
        self.assertIsNone(e)
        item = next(x for x in r.ranking if x.symbol == "NOOIUSDT")
        self.assertIn("OI_MISSING", item.flags)
        self.assertIn("FUNDING_MISSING", item.flags)
        self.assertEqual((item.components["O"], item.components["F"]), (0.0, 0.0))

    def test_stale_oi_only_flags(self):
        s = make_snapshot("OLDOI")
        s = dataclasses.replace(s, open_interest=dataclasses.replace(s.open_interest, time_ms=NOW - 3_600_000))
        r, e = scan_with(s)
        self.assertIsNone(e)
        self.assertIn("OI_UNUSABLE", next(x for x in r.ranking if x.symbol == "OLDOI").flags)


class NoTradeTests(unittest.TestCase):
    def test_connector_failure_gives_no_ranking(self):
        r = VolatilityHunter().scan(make_universe(10), NOW, collection_error="RateLimitError")
        self.assertEqual((r.status, r.no_trade_reason), (ScanStatus.NO_TRADE, NoTradeReason.CONNECTOR_FAILURE))
        self.assertEqual(r.ranking, ())

    def test_feed_down_withholds_ranking(self):
        r = VolatilityHunter().scan(make_universe(10), NOW, feed=FeedStatus(False, "websocket desconectado"))
        self.assertEqual(r.no_trade_reason, NoTradeReason.FEED_DOWN)
        self.assertEqual(r.ranking, ())
        ok = VolatilityHunter().scan(make_universe(10), NOW, feed=FeedStatus(True))
        self.assertEqual(ok.status, ScanStatus.OK)

    def test_no_eligible(self):
        snaps = [make_snapshot(f"X{i}USDT", seed=i, status="BREAK") for i in range(10)]
        r = VolatilityHunter().scan(snaps, NOW)
        self.assertEqual(r.no_trade_reason, NoTradeReason.NO_ELIGIBLE_INSTRUMENTS)
        self.assertEqual(r.excluded_counts, {"NOT_ELIGIBLE_INSTRUMENT": 10})

    def test_empty_input(self):
        self.assertEqual(VolatilityHunter().scan([], NOW).no_trade_reason, NoTradeReason.NO_ELIGIBLE_INSTRUMENTS)

    def test_universe_too_small(self):
        r = VolatilityHunter().scan(make_universe(3), NOW)
        self.assertEqual(r.no_trade_reason, NoTradeReason.UNIVERSE_TOO_SMALL)
        self.assertEqual(r.ranking, ())


class ReproducibilityTests(unittest.TestCase):
    def test_same_inputs_same_digest_and_order_independent(self):
        h = VolatilityHunter()
        base = make_universe(10)
        d1 = h.scan(base, NOW).digest()
        self.assertEqual(d1, h.scan(make_universe(10), NOW).digest())
        shuffled = list(base)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(d1, h.scan(shuffled, NOW).digest())

    def test_digest_changes_with_data(self):
        h = VolatilityHunter()
        other = make_universe(10)
        other[0] = make_snapshot("T00USDT", seed=999, vol=0.01)
        self.assertNotEqual(h.scan(make_universe(10), NOW).digest(), h.scan(other, NOW).digest())

    def test_tie_break_by_symbol(self):
        a = [make_snapshot(f"S{i}USDT", seed=5) for i in "ZYXWVUTSR"]
        r = VolatilityHunter().scan(a, NOW)
        self.assertEqual([x.symbol for x in r.ranking], sorted(x.symbol for x in r.ranking))

    def test_outlier_does_not_collapse_ranking(self):
        h = VolatilityHunter()
        base = make_universe(10)
        r0 = h.scan(base, NOW)
        mega = base[:-1] + [make_snapshot("T09USDT", seed=109, vol=0.0015 + 0.0003 * 9, qv24=1e13, spread_bps=0.5 + 0.4 * 9,
                                          funding=0.0005, depth_per_level=20_000 + 45_000)]
        r1 = h.scan(mega, NOW)
        s0 = {x.symbol: x.score for x in r0.ranking if x.symbol != "T09USDT"}
        s1 = {x.symbol: x.score for x in r1.ranking if x.symbol != "T09USDT"}
        self.assertLess(max(abs(s0[k] - s1[k]) for k in s0), 0.1)


class MetricAndRegimeTests(unittest.TestCase):
    def test_spread_and_depth_units(self):
        self.assertAlmostEqual(spread_bps(99.99, 100.01), 2.0, places=6)
        snap = OrderBookSnapshot("X", 1, 0, (BookLevel(99.99, 10), BookLevel(99.95, 10), BookLevel(99.0, 10)),
                                 (BookLevel(100.01, 5), BookLevel(100.05, 5), BookLevel(101, 5)))
        bid, ask, trunc = depth_in_band(snap, 10)   # ±10 bps de mid=100
        self.assertAlmostEqual(bid, 99.99 * 10 + 99.95 * 10, places=6)
        self.assertAlmostEqual(ask, 100.01 * 5 + 100.05 * 5, places=6)
        self.assertFalse(trunc)
        _, _, trunc = depth_in_band(OrderBookSnapshot("X", 1, 0, snap.bids[:2], snap.asks[:2]), 10)
        self.assertTrue(trunc)

    def test_metric_values_on_constant_range(self):
        s = make_snapshot("ZZ00USDT")
        r = VolatilityHunter().scan(make_universe(9) + [s], NOW)
        m = next(x for x in r.ranking if x.symbol == "ZZ00USDT").metrics
        self.assertAlmostEqual(m.atr_bps, m.atr_pct * 100, places=9)
        self.assertAlmostEqual(m.spread_bps, 1.0, places=6)
        self.assertAlmostEqual(m.mark_index_dev_bps, 2.0, delta=0.01)
        self.assertGreaterEqual(m.depth_usd, 50_000)

    def test_regimes(self):
        p = ScannerParams()
        up = classify_regime(make_candles("U", seed=3, drift=0.0015, vol=0.0005), p)
        down = classify_regime(make_candles("D", seed=3, drift=-0.0015, vol=0.0005), p)
        self.assertEqual((up.label, down.label), (Regime.TREND_UP, Regime.TREND_DOWN))
        calm = make_candles("R", seed=4, vol=0.001)
        hv = calm[:-5] + [dataclasses.replace(c, high=c.high * 1.05, low=c.low * 0.95) for c in calm[-5:]]
        self.assertEqual(classify_regime(hv, p).label, Regime.HIGH_VOLATILITY)

    def test_params_validation(self):
        with self.assertRaises(ParamsError):
            ScannerParams(weights=(("A", 0.5), ("L", 0.5), ("M", 0.2), ("O", 0.1), ("F", 0.1), ("R", 0.1)))
        with self.assertRaises(ParamsError):
            ScannerParams(min_candles=100)
        with self.assertRaises(ParamsError):
            ScannerParams(candle_limit=2000)
        self.assertEqual(ScannerParams().weights_map["A"], 0.25)

    def test_report_carries_experimental_notice(self):
        r = VolatilityHunter().scan(make_universe(10), NOW)
        self.assertIn("No es una señal", r.notice)
        self.assertEqual(r.to_dict()["params"]["weights"][0], ["A", 0.25])


if __name__ == "__main__":
    unittest.main()
