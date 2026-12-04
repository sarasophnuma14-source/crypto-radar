import random
import unittest

from market_radar.config import Settings
from market_radar.connectors.binance import errors as E
from market_radar.connectors.binance.ratelimit import WeightLimiter
from market_radar.connectors.binance.rest import BinanceUSDMPublicClient, endpoint_weight
from market_radar.domain.models import DataValidationError, Universe

from .helpers import FakeClock, FakeTransport, TransportError, err, fixture, ok


def make_client(responses, **kw):
    clk = FakeClock()
    lim = WeightLimiter(2400, 0.6, clock=clk, sleep=clk.sleep)
    tr = FakeTransport(responses)
    c = BinanceUSDMPublicClient(Settings(log_level="CRITICAL"), transport=tr, limiter=lim, sleep=clk.sleep, rng=random.Random(1),
                                clock_ms=lambda: 1700000000000 + 3 * 60000 + 30000, **kw)
    return c, tr, clk


class ExchangeInfoTests(unittest.TestCase):
    def setUp(self):
        c, _, _ = make_client([ok(fixture("exchange_info.json"))])
        self.info = c.exchange_info()
        self.by = {i.symbol: i for i in self.info.instruments}

    def test_contract_specs_parsed(self):
        b = self.by["BTCUSDT"]
        self.assertEqual(str(b.tick_size), "0.10")
        self.assertEqual(str(b.step_size), "0.001")
        self.assertEqual(str(b.min_notional), "100")
        self.assertTrue(b.rules_complete and b.eligible)
        self.assertEqual(self.info.rate_limits[0].limit, 2400)

    def test_ineligible_variants(self):
        self.assertFalse(self.by["OLDUSDT"].eligible)  # suspendido
        self.assertFalse(self.by["NOFILTERUSDT"].rules_complete)  # reglas desconocidas
        self.assertFalse(self.by["NOFILTERUSDT"].eligible)
        self.assertEqual(self.by["BTCUSDT_261225"].universe, Universe.DELIVERY)
        self.assertFalse(self.by["BTCUSDT_261225"].eligible)
        self.assertEqual(self.by["FUTUSDT"].universe, Universe.UNKNOWN)
        self.assertFalse(self.by["FUTUSDT"].eligible)
        self.assertFalse(self.by["TSLAUSDT"].eligible)  # TradFi no elegible sin adaptador

    def test_malformed(self):
        c, _, _ = make_client([ok({"nope": 1})])
        with self.assertRaises(DataValidationError):
            c.exchange_info()


class MarketDataParsingTests(unittest.TestCase):
    def test_klines_and_open_candle_flag(self):
        c, tr, _ = make_client([ok(fixture("klines_1m.json"))])
        ks = c.klines("BTCUSDT", "1m", limit=6)
        self.assertEqual(len(ks), 6)
        # now = t0 + 3.5 min: velas 0..2 cerradas, 3 en formación (close_time 3m59.999 > now), 4 y 5 futuras/abiertas
        self.assertEqual([k.closed for k in ks], [True, True, True, False, False, False])
        self.assertIn("symbol=BTCUSDT", tr.urls[0])
        self.assertIn("/fapi/v1/klines", tr.urls[0])

    def test_depth_mark_funding_oi_aggtrades(self):
        c, _, _ = make_client([ok(fixture("depth.json")), ok(fixture("premium_index.json")),
                               ok(fixture("funding_history.json")), ok(fixture("open_interest.json")),
                               ok(fixture("agg_trades.json"))])
        d = c.depth("BTCUSDT", 100)
        self.assertEqual(d.last_update_id, 1000)
        self.assertEqual(d.bids[0].price, 99.9)
        m = c.mark_price("BTCUSDT")
        self.assertAlmostEqual(m.funding_rate, 0.0001)
        self.assertEqual(m.index_price, 100.02)
        f = c.funding_history("BTCUSDT")
        self.assertEqual(len(f), 2)
        self.assertIsNone(f[1].mark_price)  # markPrice vacío -> None, no 0
        self.assertEqual(c.open_interest("BTCUSDT").open_interest, 12345.678)
        t = c.agg_trades("BTCUSDT")
        self.assertEqual([x.agg_id for x in t], [26129, 26130])
        self.assertTrue(t[0].buyer_is_maker)

    def test_nan_and_missing_fields_rejected(self):
        bad = fixture("klines_1m.json")
        bad[0][1] = "NaN"
        c, _, _ = make_client([ok(bad)])
        with self.assertRaises(DataValidationError):
            c.klines("BTCUSDT", "1m")
        c, _, _ = make_client([ok({"symbol": "BTCUSDT"})])
        with self.assertRaises(DataValidationError):
            c.open_interest("BTCUSDT")

    def test_argument_validation(self):
        c, _, _ = make_client([])
        with self.assertRaises(ValueError):
            c.depth("BTCUSDT", 7)
        with self.assertRaises(ValueError):
            c.klines("BTCUSDT", "1m", limit=2000)
        with self.assertRaises(ValueError):
            c.open_interest_hist("BTCUSDT", period="3m")


class ErrorHandlingTests(unittest.TestCase):
    def test_429_cooldown_no_retry(self):
        c, tr, _ = make_client([err(429, headers={"retry-after": "7"})])
        with self.assertRaises(E.RateLimitError) as cm:
            c.ping()
        self.assertEqual(cm.exception.retry_after_s, 7.0)
        self.assertEqual(len(tr.urls), 1)

    def test_418_bans_and_blocks_next_calls(self):
        c, tr, _ = make_client([err(418, headers={"retry-after": "300"})])
        with self.assertRaises(E.IpBannedError):
            c.ping()
        with self.assertRaises(E.IpBannedError):  # el limitador bloquea localmente sin tocar la red
            c.ping()
        self.assertEqual(len(tr.urls), 1)

    def test_451_geo_not_retried(self):
        c, tr, _ = make_client([err(451)])
        with self.assertRaises(E.GeoRestrictedError):
            c.exchange_info()
        self.assertEqual(len(tr.urls), 1)

    def test_5xx_retried_then_succeeds(self):
        c, tr, clk = make_client([err(503), TransportError("timeout"), ok({})])
        self.assertTrue(c.ping())
        self.assertEqual(len(tr.urls), 3)
        self.assertEqual(len(clk.slept), 2)

    def test_5xx_exhausted(self):
        c, tr, _ = make_client([err(500)] * 4)
        with self.assertRaises(E.TransientServerError):
            c.ping()
        self.assertEqual(len(tr.urls), 4)

    def test_api_error_with_code(self):
        c, _, _ = make_client([err(400, {"code": -1121, "msg": "Invalid symbol."})])
        with self.assertRaises(E.BinanceAPIError) as cm:
            c.mark_price("XXX")
        self.assertEqual(cm.exception.code, -1121)

    def test_invalid_json(self):
        from market_radar.connectors.binance.rest import TransportResponse
        c, _, _ = make_client([TransportResponse(200, {}, b"<html>")])
        with self.assertRaises(DataValidationError):
            c.ping()

    def test_forbidden_endpoint(self):
        c, tr, _ = make_client([])
        with self.assertRaises(E.ForbiddenEndpoint):
            c._get("/fapi/v1/leverage")
        self.assertEqual(tr.urls, [])


class RateLimiterTests(unittest.TestCase):
    def test_weights(self):
        self.assertEqual(endpoint_weight("/fapi/v1/depth", {"limit": 1000}), 20)
        self.assertEqual(endpoint_weight("/fapi/v1/klines", {"limit": 1500}), 10)
        self.assertEqual(endpoint_weight("/fapi/v1/premiumIndex", {}), 10)
        self.assertEqual(endpoint_weight("/fapi/v1/premiumIndex", {"symbol": "X"}), 1)

    def test_waits_when_budget_exhausted(self):
        clk = FakeClock()
        lim = WeightLimiter(100, 1.0, clock=clk, sleep=clk.sleep)
        lim.acquire(60)
        lim.acquire(40)
        self.assertEqual(clk.slept, [])
        lim.acquire(10)  # presupuesto agotado: debe esperar a que expire la ventana
        self.assertTrue(sum(clk.slept) >= 60)
        self.assertEqual(lim.used(), 10)

    def test_server_weight_header_is_respected(self):
        clk = FakeClock()
        lim = WeightLimiter(100, 1.0, clock=clk, sleep=clk.sleep)
        lim.observe_server_weight(95)
        lim.acquire(10)
        self.assertTrue(sum(clk.slept) > 0)

    def test_cooldown_after_429(self):
        clk = FakeClock()
        lim = WeightLimiter(100, 1.0, clock=clk, sleep=clk.sleep)
        lim.cooldown(30)
        lim.acquire(1)
        self.assertGreaterEqual(sum(clk.slept), 30)

    def test_weight_above_budget(self):
        lim = WeightLimiter(100, 0.5)
        with self.assertRaises(ValueError):
            lim.acquire(51)


if __name__ == "__main__":
    unittest.main()
