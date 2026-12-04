import unittest
from dataclasses import replace

from market_radar.connectors.binance import parsers as P
from market_radar.data.instruments import InstrumentRegistry
from market_radar.data.validation import check_series, closed_only, is_stale, validate_candle
from market_radar.domain.models import Candle, DataValidationError

from .helpers import fixture


def candles(n=5, step=60000, start=0):
    return [Candle("BTCUSDT", "1m", start + i * step, start + i * step + step - 1, 100, 101, 99, 100.5, 1, 100, 5, 1, 100)
            for i in range(n)]


class CandleValidationTests(unittest.TestCase):
    def test_valid_series(self):
        r = check_series(candles())
        self.assertTrue(r.ok)

    def test_missing_bars_gap(self):
        cs = candles()
        del cs[2]
        r = check_series(cs)
        self.assertEqual((r.gaps, r.missing_bars), (1, 1))
        self.assertFalse(r.ok)

    def test_duplicates_and_out_of_order(self):
        cs = candles()
        r = check_series(cs[:3] + [cs[2]])
        self.assertEqual(r.duplicates, 1)
        r = check_series([cs[0], cs[2], cs[1]])
        self.assertEqual(r.out_of_order, 1)

    def test_incoherent_ohlc(self):
        bad = replace(candles(1)[0], high=98)
        with self.assertRaises(DataValidationError):
            validate_candle(bad)
        self.assertEqual(check_series([bad]).invalid, 1)
        with self.assertRaises(DataValidationError):
            validate_candle(replace(candles(1)[0], low=-1))

    def test_closed_only_and_staleness(self):
        cs = candles(3)
        cs[-1] = replace(cs[-1], closed=False)
        self.assertEqual(len(closed_only(cs)), 2)
        self.assertTrue(is_stale(1000, 10_000, 5_000))
        self.assertFalse(is_stale(8000, 10_000, 5_000))

    def test_unsupported_interval(self):
        with self.assertRaises(DataValidationError):
            check_series([replace(candles(1)[0], interval="7m"), replace(candles(2)[1], interval="7m")])


class InstrumentRegistryTests(unittest.TestCase):
    def setUp(self):
        self.insts = list(P.parse_exchange_info(fixture("exchange_info.json")).instruments)

    def test_initial_load_and_eligibility(self):
        reg = InstrumentRegistry()
        ch = reg.update(self.insts)
        self.assertEqual({c.kind for c in ch}, {"ADDED"})
        self.assertEqual([i.symbol for i in reg.eligible()], ["BTCUSDT", "ETHUSDT"])

    def test_contract_rule_change_detected(self):
        reg = InstrumentRegistry()
        reg.update(self.insts)
        changed = [replace(i, tick_size=i.tick_size * 10) if i.symbol == "BTCUSDT" else i for i in self.insts]
        ch = reg.update(changed)
        self.assertEqual([(c.symbol, c.kind) for c in ch], [("BTCUSDT", "RULES_CHANGED")])

    def test_status_change_and_removal(self):
        reg = InstrumentRegistry()
        reg.update(self.insts)
        new = [replace(i, status="BREAK") if i.symbol == "ETHUSDT" else i for i in self.insts if i.symbol != "OLDUSDT"]
        kinds = {(c.symbol, c.kind) for c in reg.update(new)}
        self.assertEqual(kinds, {("ETHUSDT", "RULES_CHANGED"), ("OLDUSDT", "REMOVED")})
        self.assertEqual([i.symbol for i in reg.eligible()], ["BTCUSDT"])


if __name__ == "__main__":
    unittest.main()
