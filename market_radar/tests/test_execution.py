import hashlib
import hmac
import io
import json
import logging
import os
import unittest
from decimal import Decimal as D
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

from market_radar.config import LiveTradingForbidden
from market_radar.connectors.binance.errors import (BinanceAPIError, ForbiddenEndpoint, IpBannedError, RateLimitError,
                                                    TransportError)
from market_radar.connectors.binance.rest import TransportResponse
from market_radar.domain.models import Instrument, Universe
from market_radar.execution.adapter import BinanceTestnetAdapter, OrderOutcomeUnknown
from market_radar.execution.credentials import CredentialsMissing, TestnetCredentials, load_testnet_credentials
from market_radar.execution.guard import Environment, assert_order_allowed
from market_radar.execution.order_manager import OrderManager, client_id
from market_radar.execution.reconciler import Reconciler
from market_radar.logging_utils import JsonFormatter
from market_radar.paper.sim_exchange import SimExchange
from market_radar.persistence import AuditStore, SignalStatus
from market_radar.risk import RiskManager, RiskParams
from market_radar.strategies.ema20_retest import Signal

INST = Instrument("BTCUSDT", "BTCUSDT", "PERPETUAL", "TRADING", "BTC", "USDT", "USDT", 2, 3, D("0.10"), D("0.001"),
                  D("0.001"), D("1000"), D("100"), None, None, None, Universe.CRYPTO_PERP)
NOW = 1_700_000_000_000
SECRET = "s3cr3t-value-DO-NOT-LEAK"
CREDS = TestnetCredentials("key-abc", SECRET)


def sig(direction="LONG", sid="BTCUSDT:LONG:1", stop=49_500.0):
    return Signal(sid, "BTCUSDT", direction, 50_000.0, 100.0, 50_100.0, 1, 49_800.0, 2, 50_050.0, 3, stop, "retest_ema20_rejection")


def resp(status=200, body=None, headers=None):
    return TransportResponse(status, headers or {}, json.dumps(body if body is not None else {}).encode())


class FakeSigned:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, method, url, headers, timeout):
        self.calls.append((method, url, headers))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class BarrierTests(unittest.TestCase):
    def test_live_environment_always_rejected(self):
        for env in ({}, {"BINANCE_LIVE_ENABLED": "false"}):
            with self.assertRaises(LiveTradingForbidden):
                assert_order_allowed(Environment.LIVE, "https://fapi.binance.com", env)

    def test_env_var_cannot_enable_anything(self):
        for v in ("true", "1", "yes", "TRUE", "enabled", "x"):
            for e in (Environment.PAPER, Environment.TESTNET):
                with self.assertRaises(LiveTradingForbidden):
                    assert_order_allowed(e, "https://testnet.binancefuture.com", {"BINANCE_LIVE_ENABLED": v})

    def test_absent_variable_means_blocked_live_but_testnet_ok(self):
        assert_order_allowed(Environment.TESTNET, "https://testnet.binancefuture.com", {})
        with self.assertRaises(LiveTradingForbidden):
            assert_order_allowed(Environment.LIVE, None, {})

    def test_production_and_unknown_hosts_rejected_for_orders(self):
        for url in ("https://fapi.binance.com", "https://evil.example.com", "http://testnet.binancefuture.com", ""):
            with self.assertRaises(LiveTradingForbidden):
                assert_order_allowed(Environment.TESTNET, url, {})
            with self.assertRaises(LiveTradingForbidden):
                BinanceTestnetAdapter(CREDS, url)

    def test_order_manager_rejects_real_environment_adapter(self):
        ex = SimExchange()
        ex.environment = Environment.LIVE        # un adaptador "real" nunca pasa la barrera
        om = OrderManager(ex, AuditStore(), RiskManager(), lambda s: INST)
        with self.assertRaises(LiveTradingForbidden):
            om.submit(sig(), 50_000.0)
        self.assertEqual(ex.calls, [])

    def test_set_live_env_blocks_manager_even_for_testnet(self):
        om = OrderManager(SimExchange(), AuditStore(), RiskManager(), lambda s: INST)
        with mock.patch.dict(os.environ, {"BINANCE_LIVE_ENABLED": "true"}):
            with self.assertRaises(LiveTradingForbidden):
                om.submit(sig(), 50_000.0)

    def test_missing_credentials(self):
        for env in ({}, {"BINANCE_TESTNET_API_KEY": "k"}, {"BINANCE_TESTNET_API_SECRET": "s"}, {"BINANCE_TESTNET_API_KEY": " ",
                                                                                                "BINANCE_TESTNET_API_SECRET": "s"}):
            with self.assertRaises(CredentialsMissing):
                load_testnet_credentials(env)

    def test_production_key_variables_are_ignored(self):
        with self.assertRaises(CredentialsMissing):
            load_testnet_credentials({"BINANCE_API_KEY": "real", "BINANCE_API_SECRET": "real"})

    def test_credentials_never_in_repr(self):
        self.assertNotIn(SECRET, repr(CREDS)); self.assertNotIn(SECRET, str(CREDS)); self.assertNotIn("key-abc", repr(CREDS))

    def test_no_live_switch_in_source(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        for f in (root / "execution").glob("*.py"):
            src = f.read_text()
            self.assertNotIn("live_enabled=True", src)
            self.assertNotIn("Environment.LIVE:", src.replace("env is Environment.LIVE or", ""))


class AdapterTests(unittest.TestCase):
    def adapter(self, responses, **kw):
        t = FakeSigned(responses)
        a = BinanceTestnetAdapter(CREDS, transport=t, clock_ms=lambda: NOW, sleep=lambda s: None, **kw)
        return a, t

    def test_signature_and_header(self):
        a, t = self.adapter([resp(body=[{"asset": "USDT", "balance": "100", "availableBalance": "90"}])])
        b = a.get_balance()
        self.assertEqual((b.wallet, b.available), (D(100), D(90)))
        m, url, headers = t.calls[0]
        q = dict(parse_qsl(urlsplit(url).query))
        sig_ = q.pop("signature")
        qs = urlsplit(url).query.rsplit("&signature=", 1)[0]
        self.assertEqual(sig_, hmac.new(SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest())
        self.assertEqual(headers["X-MBX-APIKEY"], "key-abc")
        self.assertNotIn("key-abc", url); self.assertNotIn(SECRET, url)

    def test_forbidden_endpoints(self):
        a, _ = self.adapter([])
        for m, p in (("POST", "/sapi/v1/capital/withdraw/apply"), ("POST", "/fapi/v1/leverage"), ("GET", "/fapi/v1/listenKey"),
                     ("DELETE", "/fapi/v1/allOpenOrders")):
            with self.assertRaises(ForbiddenEndpoint):
                a._signed(m, p, {})

    def test_rate_limit_429_and_418(self):
        a, _ = self.adapter([resp(429, {}, {"retry-after": "7"})])
        with self.assertRaises(RateLimitError):
            a.get_positions()
        a, _ = self.adapter([resp(418, {}, {"retry-after": "30"})])
        with self.assertRaises(IpBannedError):
            a.get_positions()

    def test_read_retries_transient_failures(self):
        a, t = self.adapter([resp(503), TransportError("x"), resp(200, [])])
        self.assertEqual(a.get_positions(), [])
        self.assertEqual(len(t.calls), 3)

    def test_write_timeout_is_never_retried_blindly(self):
        a, t = self.adapter([TransportError("timeout")])
        with self.assertRaises(OrderOutcomeUnknown):
            a.place_market("BTCUSDT", "BUY", D("0.1"), "cid")
        self.assertEqual(len(t.calls), 1)
        a, t = self.adapter([resp(502)])
        with self.assertRaises(OrderOutcomeUnknown):
            a.place_market("BTCUSDT", "BUY", D("0.1"), "cid")
        self.assertEqual(len(t.calls), 1)

    def test_api_error_and_order_not_found(self):
        a, _ = self.adapter([resp(400, {"code": -2010, "msg": "insufficient"})])
        with self.assertRaises(BinanceAPIError) as cm:
            a.place_market("BTCUSDT", "BUY", D("1"), "cid")
        self.assertEqual(cm.exception.code, -2010)
        a, _ = self.adapter([resp(400, {"code": -2013, "msg": "Order does not exist"})])
        self.assertIsNone(a.get_order("BTCUSDT", "cid"))

    def test_conditional_uses_algo_endpoint(self):
        a, t = self.adapter([resp(200, {"symbol": "BTCUSDT", "side": "SELL", "clientAlgoId": "c", "algoId": 5,
                                        "algoStatus": "NEW", "orderType": "STOP_MARKET", "triggerPrice": "49500",
                                        "quantity": "0.1"})])
        o = a.place_conditional("BTCUSDT", "SELL", "STOP_MARKET", D("49500.0"), D("0.100"), "c")
        self.assertTrue(o.is_algo)
        url = t.calls[0][1]
        self.assertIn("/fapi/v1/algoOrder", url); self.assertIn("triggerPrice=49500", url); self.assertIn("reduceOnly=true", url)
        with self.assertRaises(ForbiddenEndpoint):
            a.place_conditional("BTCUSDT", "SELL", "MARKET", D(1), D(1), "c")

    def test_logs_do_not_leak_secret(self):
        buf = io.StringIO(); h = logging.StreamHandler(buf); h.setFormatter(JsonFormatter())
        log = logging.getLogger("market_radar.execution.testnet"); log.addHandler(h)
        try:
            a, _ = self.adapter([resp(400, {"code": -1, "msg": f"bad signature=abc123 secret={SECRET}"})])
            with self.assertRaises(BinanceAPIError):
                a.get_positions()
        finally:
            log.removeHandler(h)
        self.assertNotIn(SECRET, buf.getvalue()); self.assertNotIn("abc123", buf.getvalue())


class Base(unittest.TestCase):
    def setUp(self):
        self.ex = SimExchange(10_000.0, start_ms=NOW)
        self.ex.set_price("BTCUSDT", 50_000.0)
        self.store = AuditStore(clock_ms=lambda: NOW)
        self.risk = RiskManager(RiskParams())
        self.ready = True
        self.om = OrderManager(self.ex, self.store, self.risk, lambda s: INST if s == "BTCUSDT" else None,
                               entries_allowed=lambda: self.ready, clock_ms=lambda: NOW, sleep=lambda s: None)

    def types(self, sid="BTCUSDT:LONG:1"):
        return self.store.reconstruct(sid)


class OrderManagerTests(Base):
    def test_long_entry_opens_with_sl_tp_and_one_percent_risk(self):
        r = self.om.submit(sig(), 50_000.0)
        self.assertEqual(r.status, "OPEN")
        pos = self.ex.get_positions()
        self.assertEqual(len(pos), 1); self.assertGreater(pos[0].qty, 0)
        orders = self.ex.get_open_orders("BTCUSDT")
        self.assertEqual({o.type for o in orders}, {"STOP_MARKET", "TAKE_PROFIT_MARKET"})
        stop = next(o for o in orders if o.type == "STOP_MARKET"); tp = next(o for o in orders if o.type == "TAKE_PROFIT_MARKET")
        self.assertEqual((stop.side, tp.side), ("SELL", "SELL"))
        rec = self.store.get_signal("BTCUSDT:LONG:1")
        self.assertEqual(rec["status"], SignalStatus.OPEN)
        self.assertLessEqual(rec["plan"]["est_risk"], 100.0 + 1e-6)
        r_eff = D(rec["plan"]["fill_price"]) - D(rec["plan"]["stop"])
        self.assertGreaterEqual(tp.trigger_price - D(rec["plan"]["fill_price"]), 2 * r_eff)   # TP >= 2R efectivo

    def test_audit_trail_reconstructs_lifecycle(self):
        self.om.submit(sig(), 50_000.0)
        t = self.types()
        self.assertEqual(t[:5], ["SIGNAL_CONFIRMED", "ENTRY_SENT", "ENTRY_FILLED", "RISK_RECALCULATED",
                         "PROTECTIVE_PLACED"])        # RISK_RECALCULATED: nuevo evento de auditoría post-fill
        self.assertEqual(t[-1], "POSITION_OPEN")

    def test_take_profit_closes_with_net_positive_result(self):
        self.om.submit(sig(), 50_000.0)
        tp = next(o for o in self.ex.get_open_orders() if o.type == "TAKE_PROFIT_MARKET")
        self.ex.set_price("BTCUSDT", float(tp.trigger_price))
        closed = self.om.sync_closed()
        self.assertEqual(closed[0]["exit_reason"], "TAKE_PROFIT")
        self.assertGreater(closed[0]["net_pnl"], 0); self.assertGreater(closed[0]["fees"], 0)
        self.assertAlmostEqual(closed[0]["r_multiple"], 2.0, delta=0.35)
        self.assertEqual(self.ex.get_open_orders(), [])
        self.assertEqual(self.risk.s.open_symbols, {})

    def test_stop_loss_loss_is_about_one_percent(self):
        self.om.submit(sig(), 50_000.0)
        st = next(o for o in self.ex.get_open_orders() if o.type == "STOP_MARKET")
        self.ex.set_price("BTCUSDT", float(st.trigger_price))
        c = self.om.sync_closed()[0]
        self.assertEqual(c["exit_reason"], "STOP_LOSS")
        self.assertLess(c["net_pnl"], 0); self.assertGreaterEqual(c["net_pnl"], -100.0 - 1e-6)

    def test_short_entry(self):
        r = self.om.submit(sig("SHORT", "BTCUSDT:SHORT:1", stop=50_500.0), 50_000.0)
        self.assertEqual(r.status, "OPEN")
        self.assertLess(self.ex.get_positions()[0].qty, 0)

    def test_duplicate_signal_does_not_duplicate_orders(self):
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "OPEN")
        n = len(self.ex.fills)
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "DUPLICATE")
        self.assertEqual(len(self.ex.fills), n)

    def test_second_signal_same_symbol_blocked_by_existing_position(self):
        self.om.submit(sig(), 50_000.0)
        r = self.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0)
        self.assertEqual(r.reason, "EXISTING_POSITION_OR_ORDERS")
        self.assertEqual(len(self.ex.get_positions()), 1)

    def test_timeout_after_execution_resolved_without_resend(self):
        self.ex.ghost_next_write = True
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "OPEN")
        self.assertEqual(len([f for f in self.ex.fills if f.client_id == client_id("BTCUSDT:LONG:1", "E")]), 1)

    def test_timeout_without_execution_not_blindly_resent(self):
        self.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        r = self.om.submit(sig(), 50_000.0)
        # corregido (auditoría): un timeout sin rastro NO es FAILED definitivo, queda pendiente de resolución
        self.assertEqual((r.status, r.reason), ("PENDING", "ENTRY_OUTCOME_UNKNOWN"))
        self.assertEqual(self.ex.get_positions(), [])
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "DUPLICATE")      # no hay reintento ciego
        self.assertEqual(self.ex.get_positions(), [])

    def test_binance_failure_on_entry(self):
        self.ex.fail_next = [BinanceAPIError(400, -2019, "Margin is insufficient")]
        r = self.om.submit(sig(), 50_000.0)
        self.assertEqual((r.status, r.reason), ("FAILED", "ENTRY_REJECTED"))
        self.assertEqual(self.ex.get_positions(), [])

    def test_failed_stop_triggers_emergency_close(self):
        self.ex.fail_conditional = True
        r = self.om.submit(sig(), 50_000.0)
        self.assertEqual((r.status, r.reason), ("FAILED", "STOP_NOT_PLACED"))
        self.assertEqual(self.ex.get_positions(), [])
        self.assertIn("EMERGENCY_CLOSE", self.types())

    def test_failed_stop_and_failed_close_halts_system(self):
        self.ex.fail_conditional = True
        orig = self.ex.place_market
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise BinanceAPIError(500, -1, "down")
            return orig(*a, **k)
        self.ex.place_market = flaky
        self.om.submit(sig(), 50_000.0)
        self.assertTrue(self.risk.s.manual_halt)
        self.assertEqual(self.om.submit(sig(sid="BTCUSDT:LONG:9"), 50_000.0).status, "REJECTED")

    def test_system_not_ready_blocks(self):
        self.ready = False
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "BLOCKED")
        self.assertEqual(self.ex.calls, [])

    def test_unknown_symbol_and_bad_stop_rejected(self):
        s = Signal("XYZUSDT:LONG:1", "XYZUSDT", "LONG", 1, 1, 1, 1, 1, 1, 1, 1, 0.9, "r")
        self.assertEqual(self.om.submit(s, 1.0).reason, "INSTRUMENT_RULES_UNAVAILABLE")
        self.assertEqual(self.om.submit(sig(sid="b", stop=51_000.0), 50_000.0).reason, "STOP_WRONG_SIDE")
        self.assertEqual(self.ex.calls, [])

    def test_exposure_and_position_limits(self):
        rm = RiskManager(RiskParams(max_open_positions=1))
        om = OrderManager(self.ex, self.store, rm, lambda s: INST, clock_ms=lambda: NOW, sleep=lambda s: None)
        rm.record_open("ETHUSDT", 1.0)
        self.assertEqual(om.submit(sig(), 50_000.0).reason, "MAX_POSITIONS")

    def test_exchange_outage_before_entry_fails_closed(self):
        self.ex.get_balance = lambda: (_ for _ in ()).throw(RateLimitError(60))
        self.assertEqual(self.om.submit(sig(), 50_000.0).status, "FAILED")
        self.assertEqual(self.ex.calls, [])

    def test_three_consecutive_losses_pause(self):
        for i in range(3):
            self.om.submit(sig(sid=f"BTCUSDT:LONG:{i + 10}"), 50_000.0)
            st = next(o for o in self.ex.get_open_orders() if o.type == "STOP_MARKET")
            self.ex.set_price("BTCUSDT", float(st.trigger_price))
            self.om.sync_closed()
            self.ex.set_price("BTCUSDT", 50_000.0)
        self.assertEqual(self.om.submit(sig(sid="BTCUSDT:LONG:99"), 50_000.0).reason, "PAUSED_CONSECUTIVE_LOSSES")


class ReconcilerTests(Base):
    def restart(self):
        risk = RiskManager(RiskParams())
        om = OrderManager(self.ex, self.store, risk, lambda s: INST if s == "BTCUSDT" else None, clock_ms=lambda: NOW,
                          sleep=lambda s: None)
        return om, Reconciler(self.ex, self.store, om), risk

    def test_restart_with_open_position_no_duplicates(self):
        self.om.submit(sig(), 50_000.0)
        fills = len(self.ex.fills)
        om2, rec, risk2 = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["orphans"] + rep["failed"] + rep["protected"], [])
        self.assertIn("BTCUSDT", risk2.s.open_symbols)
        self.assertEqual(om2.submit(sig(), 50_000.0).status, "DUPLICATE")      # misma señal tras reiniciar
        self.assertEqual(om2.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).reason, "EXISTING_POSITION_OR_ORDERS")
        self.assertEqual(len(self.ex.fills), fills)

    def test_restart_restores_missing_protection(self):
        self.om.submit(sig(), 50_000.0)
        for o in list(self.ex.get_open_orders()):
            self.ex.cancel_order("BTCUSDT", o.client_id, True)
        _, rec, _ = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["protected"], ["BTCUSDT:LONG:1"])
        self.assertEqual({o.type for o in self.ex.get_open_orders()}, {"STOP_MARKET", "TAKE_PROFIT_MARKET"})

    def test_missing_stop_unrecoverable_closes_position(self):
        self.om.submit(sig(), 50_000.0)
        for o in list(self.ex.get_open_orders()):
            self.ex.cancel_order("BTCUSDT", o.client_id, True)
        self.ex.fail_conditional = True
        _, rec, _ = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["failed"], ["BTCUSDT:LONG:1"])
        self.assertEqual(self.ex.get_positions(), [])

    def test_position_closed_while_offline_is_finalized(self):
        self.om.submit(sig(), 50_000.0)
        tp = next(o for o in self.ex.get_open_orders() if o.type == "TAKE_PROFIT_MARKET")
        self.ex.set_price("BTCUSDT", float(tp.trigger_price))
        _, rec, _ = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["closed"], ["BTCUSDT:LONG:1"])
        self.assertEqual(self.store.get_signal("BTCUSDT:LONG:1")["status"], SignalStatus.CLOSED)

    def test_crash_between_entry_and_protection(self):
        s = sig()
        self.store.claim_signal(s.signal_id, s.symbol, s.direction)
        from market_radar.risk import build_plan
        plan = build_plan("BTCUSDT", "LONG", 50_000.0, 49_500.0, 10_000.0, INST, RiskParams())
        pd = self.om._plan_dict(plan, s)
        self.store.set_status(s.signal_id, SignalStatus.ENTRY_SENT, plan=pd)
        self.ex.place_market("BTCUSDT", "BUY", plan.quantity, client_id(s.signal_id, "E"))   # el proceso murió aquí
        _, rec, _ = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["protected"], [s.signal_id])
        self.assertEqual(len(self.ex.get_open_orders()), 2)
        self.assertEqual(len([f for f in self.ex.fills if f.side == "BUY"]), 1)

    def test_crash_before_send_is_abandoned_not_resent(self):
        self.store.claim_signal("BTCUSDT:LONG:5", "BTCUSDT", "LONG")
        _, rec, _ = self.restart()
        rec.reconcile()
        self.assertEqual(self.ex.get_positions(), [])
        self.assertEqual(self.store.get_signal("BTCUSDT:LONG:5")["status"], SignalStatus.FAILED)

    def test_orphan_position_blocks_symbol_and_is_not_touched(self):
        self.ex.place_market("BTCUSDT", "BUY", D("0.1"), "manual-1")
        om2, rec, risk2 = self.restart()
        rep = rec.reconcile()
        self.assertEqual(rep["orphans"], ["BTCUSDT"])
        self.assertEqual(len(self.ex.get_positions()), 1)
        self.assertEqual(om2.submit(sig(), 50_000.0).reason, "EXISTING_POSITION_OR_ORDERS")

    def test_stale_own_orders_cancelled(self):
        self.ex.place_conditional("BTCUSDT", "SELL", "STOP_MARKET", D("49000"), D("0.1"), client_id("zzz", "S"))
        _, rec, _ = self.restart()
        rep = rec.reconcile()
        self.assertEqual(len(rep["cancelled_orders"]), 1)
        self.assertEqual(self.ex.get_open_orders(), [])


class StoreTests(unittest.TestCase):
    def test_events_are_append_only(self):
        s = AuditStore()
        s.append("X", signal_id="a", api_secret="hunter2", note="signature=deadbeef")
        with self.assertRaises(Exception):
            s._db.execute("UPDATE events SET type='Y'")
        with self.assertRaises(Exception):
            s._db.execute("DELETE FROM events")
        e = s.events()[0]
        self.assertNotIn("hunter2", json.dumps(e)); self.assertNotIn("deadbeef", json.dumps(e))

    def test_claim_is_atomic_and_persistent(self):
        import tempfile
        d = tempfile.mkdtemp(); p = os.path.join(d, "a.db")
        s1 = AuditStore(p); self.assertTrue(s1.claim_signal("id", "BTCUSDT", "LONG")); s1.close()
        s2 = AuditStore(p); self.assertFalse(s2.claim_signal("id", "BTCUSDT", "LONG"))


if __name__ == "__main__":
    unittest.main()


class FillVerificationTests(Base):
    def test_filled_response_without_real_position_is_not_assumed_open(self):
        real = self.ex.get_positions
        self.ex.get_positions = lambda: []          # el exchange no muestra la posición
        r = self.om.submit(sig(), 50_000.0)
        self.assertEqual((r.status, r.reason), ("PENDING", "FILL_UNVERIFIED"))
        self.assertEqual(self.store.signals_with_status(SignalStatus.ENTRY_UNRESOLVED)[0]["signal_id"], "BTCUSDT:LONG:1")
        self.ex.get_positions = real
