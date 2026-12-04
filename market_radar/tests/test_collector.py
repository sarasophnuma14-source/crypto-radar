import unittest

from market_radar.connectors.binance.errors import GeoRestrictedError, RateLimitError, TransportError
from market_radar.domain.models import ExchangeInfo
from market_radar.scanner import RestCollector, ScannerParams, VolatilityHunter
from market_radar.tests.scanner_fixtures import NOW, make_instrument, make_snapshot


class FakeClient:
    def __init__(self, snaps, fail=None, fail_symbol=None):
        self.snaps = {s.instrument.symbol: s for s in snaps}
        self.fail, self.fail_symbol, self.calls = fail, fail_symbol, []

    def _maybe(self, name, symbol=None):
        self.calls.append((name, symbol))
        if self.fail == name:
            raise RateLimitError(1.0) if name != "geo" else GeoRestrictedError()
        if symbol and symbol == self.fail_symbol and name == "depth":
            raise TransportError("boom")

    def exchange_info(self):
        self._maybe("exchange_info")
        return ExchangeInfo(NOW, (), tuple(s.instrument for s in self.snaps.values()))

    def ticker_24h(self):
        self._maybe("ticker_24h")
        return [s.ticker for s in self.snaps.values() if s.ticker]

    def klines(self, symbol, interval, limit):
        self._maybe("klines", symbol)
        return list(self.snaps[symbol].candles)

    def depth(self, symbol, limit):
        self._maybe("depth", symbol)
        return self.snaps[symbol].depth

    def open_interest(self, symbol):
        self._maybe("open_interest", symbol)
        return self.snaps[symbol].open_interest

    def book_ticker(self):
        self._maybe("book_ticker")
        return [s.book for s in self.snaps.values()]

    def mark_prices(self):
        self._maybe("mark_prices")
        return [s.mark for s in self.snaps.values()]


def universe(n=10):
    from market_radar.tests.scanner_fixtures import make_universe
    return make_universe(n)


class CollectorTests(unittest.TestCase):
    def test_end_to_end_and_call_order(self):
        client = FakeClient(universe() + [make_snapshot("DEADUSDT", status="BREAK")])
        snaps, err = RestCollector(client).collect()
        self.assertIsNone(err)
        names = [c[0] for c in client.calls]
        self.assertEqual(names[:2], ["exchange_info", "ticker_24h"])
        self.assertEqual(names[-2:], ["book_ticker", "mark_prices"])   # lo más fresco al final
        self.assertNotIn("DEADUSDT", [c[1] for c in client.calls])     # no se piden datos a no elegibles
        r = VolatilityHunter().scan(snaps, NOW)
        self.assertEqual(len(r.ranking), 10)
        self.assertEqual(r.excluded_counts, {"NOT_ELIGIBLE_INSTRUMENT": 1})

    def test_prefilter_top_n_by_volume(self):
        client = FakeClient(universe())
        snaps, _ = RestCollector(client, ScannerParams(max_candidates=5)).collect()
        asked = {c[1] for c in client.calls if c[0] == "klines"}
        self.assertEqual(len(asked), 5)
        top5 = {s.instrument.symbol for s in sorted(universe(), key=lambda s: -s.ticker.quote_volume)[:5]}
        self.assertEqual(asked, top5)

    def test_rate_limit_aborts_whole_scan(self):
        for stage in ("exchange_info", "ticker_24h", "klines", "book_ticker", "mark_prices"):
            snaps, err = RestCollector(FakeClient(universe(), fail=stage)).collect()
            self.assertIn("RateLimitError", err, stage)
            self.assertEqual(snaps, [])
            self.assertEqual(VolatilityHunter().scan(snaps, NOW, collection_error=err).ranking, ())

    def test_symbol_failure_becomes_missing_data(self):
        client = FakeClient(universe(), fail_symbol="T03USDT")
        snaps, err = RestCollector(client).collect()
        self.assertIsNone(err)
        r = VolatilityHunter().scan(snaps, NOW)
        ex = {e.symbol: e for e in r.excluded}
        self.assertIn("COLLECTION_ERROR", [x.value for x in ex["T03USDT"].reasons])
        self.assertEqual(len(r.ranking), 9)


if __name__ == "__main__":
    unittest.main()
