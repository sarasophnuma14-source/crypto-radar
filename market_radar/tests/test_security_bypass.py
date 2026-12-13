"""Pruebas NEGATIVAS (Objetivo 1): cada una intenta eludir una protección y debe fallar cerrada."""
import ast
import io
import json
import logging
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from market_radar.config import LiveTradingForbidden, load_settings
from market_radar.connectors.binance.errors import ForbiddenEndpoint, TransportError
from market_radar.execution.adapter import ALLOWED, BinanceTestnetAdapter, OrderOutcomeUnknown
from market_radar.execution.credentials import TestnetCredentials, load_testnet_credentials
from market_radar.execution.guard import Environment, assert_order_allowed
from market_radar.execution.order_manager import OrderManager
from market_radar.logging_utils import JsonFormatter
from market_radar.paper.sim_exchange import SimExchange
from market_radar.persistence import AuditStore
from market_radar.risk import RiskManager

from .test_execution import CREDS, INST, NOW, SECRET, FakeSigned, resp, sig

PKG = Path(__file__).resolve().parents[1]
TESTNET = "https://testnet.binancefuture.com"


def adapter(responses=()):
    t = FakeSigned(responses)
    return BinanceTestnetAdapter(CREDS, transport=t, clock_ms=lambda: NOW, sleep=lambda s: None), t


class GuardBypassTests(unittest.TestCase):
    def test_url_tricks_to_reach_production_host(self):
        tricks = ["https://testnet.binancefuture.com@fapi.binance.com", "https://fapi.binance.com#@testnet.binancefuture.com",
                  "https://fapi.binance.com?x=testnet.binancefuture.com", "https://fapi.binance.com/testnet.binancefuture.com",
                  "https://testnet.binancefuture.com.evil.com", "https://evil.com/.testnet.binancefuture.com",
                  "https://testnet.binancefuture.com.", "https://testnet.binancefuture.соm", "https://tеstnet.binancefuture.com",
                  "https://fapi.binance.com\\@testnet.binancefuture.com", "//testnet.binancefuture.com", "testnet.binancefuture.com",
                  "ftp://testnet.binancefuture.com", "https://127.0.0.1", "https://localhost", None, "", " "]
        for u in tricks:
            with self.assertRaises(LiveTradingForbidden, msg=repr(u)):
                assert_order_allowed(Environment.TESTNET, u, {})
            with self.assertRaises(LiveTradingForbidden, msg=repr(u)):
                BinanceTestnetAdapter(CREDS, u)

    def test_spoofed_environment_values(self):
        for env in ("LIVE", "live", "PROD", "production", None, 0, 1, object(), "PAPER ", ""):
            with self.assertRaises(LiveTradingForbidden, msg=repr(env)):
                assert_order_allowed(env, TESTNET, {})        # type: ignore[arg-type]

    def test_every_non_false_flag_value_blocks_every_environment(self):
        for v in ("true", "True", "1", "0", "yes", "no", "on", "off", " ", "", "enabled", "false2", "nofalse", "f", "false\n1"):
            for env in (Environment.PAPER, Environment.TESTNET, Environment.LIVE):
                with self.assertRaises(LiveTradingForbidden, msg=f"{v!r}/{env}"):
                    assert_order_allowed(env, TESTNET, {"BINANCE_LIVE_ENABLED": v})

    def test_flag_set_in_real_environment_blocks_all_constructors(self):
        with mock.patch.dict(os.environ, {"BINANCE_LIVE_ENABLED": "true"}):
            for build in (lambda: SimExchange(), lambda: BinanceTestnetAdapter(CREDS), lambda: load_settings()):
                with self.assertRaises(LiveTradingForbidden):
                    build()

    def test_mutating_adapter_after_construction_is_caught_on_every_request(self):
        a, t = adapter([resp(body=[])] * 3)
        a.base_url = "https://fapi.binance.com"
        with self.assertRaises(LiveTradingForbidden):
            a.get_positions()
        a.base_url = TESTNET
        a.environment = Environment.LIVE
        with self.assertRaises(LiveTradingForbidden):
            a.get_positions()
        self.assertEqual(t.calls, [], "no debe salir ninguna petición")

    def test_allowlist_is_immutable_and_has_no_dangerous_paths(self):
        with self.assertRaises(AttributeError):
            ALLOWED.add(("POST", "/sapi/v1/capital/withdraw/apply"))     # type: ignore[attr-defined]
        for _, path in ALLOWED:
            self.assertTrue(path.startswith("/fapi/"), path)
            for bad in ("withdraw", "transfer", "listenKey", "leverage", "marginType", "apiKey", "sapi", "allOpenOrders", "batch"):
                self.assertNotIn(bad.lower(), path.lower())

    def test_path_traversal_and_method_confusion_never_reach_transport(self):
        a, t = adapter([resp(body={})] * 8)
        for m, p in (("GET", "/fapi/v1/order/../../../sapi/v1/capital/config/getall"), ("PUT", "/fapi/v1/order"),
                     ("POST", "/fapi/v1/order?x=1"), ("post", "/fapi/v1/order"), ("GET", "//sapi/v1/account"),
                     ("DELETE", "/fapi/v1/allOpenOrders"), ("POST", "/fapi/v1/batchOrders"), ("GET", "")):
            with self.assertRaises(ForbiddenEndpoint, msg=f"{m} {p}"):
                a._signed(m, p, {})
        self.assertEqual(t.calls, [])

    def test_parameter_injection_is_url_encoded(self):
        a, t = adapter([resp(body=[]), resp(body=[])])
        a.get_open_orders("BTCUSDT&side=SELL&type=MARKET")
        url = t.calls[0][1]
        self.assertEqual(url.count("symbol="), 1)
        self.assertIn("%26side%3DSELL", url)

    def test_closed_conditional_types_cannot_be_widened(self):
        from decimal import Decimal as D
        a, t = adapter()
        for typ in ("MARKET", "TRAILING_STOP_MARKET", "STOP", "LIMIT", ""):
            with self.assertRaises(ForbiddenEndpoint):
                a.place_conditional("BTCUSDT", "SELL", typ, D(1), D(1), "x")
        self.assertEqual(t.calls, [])

    def test_manager_blocks_when_adapter_is_mutated_to_production(self):
        ex = SimExchange()
        ex.environment = Environment.TESTNET
        ex.base_url = "https://fapi.binance.com"
        om = OrderManager(ex, AuditStore(), RiskManager(), lambda s: INST)
        with self.assertRaises(LiveTradingForbidden):
            om.submit(sig(), 50_000.0)
        self.assertEqual(ex.calls, [])

    def test_os_env_override_is_never_used_by_production_code(self):
        """`os_env=` permite inyectar un entorno en tests; ningún código no-test puede usarlo para saltarse la variable real."""
        for p in PKG.rglob("*.py"):
            if "tests" in p.relative_to(PKG).parts or p.name in ("config.py", "guard.py"):      # definiciones de la API (os_env solo para tests)
                continue
            for n in ast.walk(ast.parse(p.read_text())):
                if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in ("assert_order_allowed", "assert_live_disabled"):
                    self.assertFalse(any(k.arg == "os_env" for k in n.keywords), f"{p.name}:{n.lineno}")
                    max_args = 2 if n.func and getattr(n.func, "id", getattr(n.func, "attr", "")) == "assert_order_allowed" else 0
                    self.assertLessEqual(len(n.args), max_args, f"{p.name}:{n.lineno} argumento posicional extra")

    def test_live_environment_is_never_assigned_outside_guard_and_tests(self):
        for p in PKG.rglob("*.py"):
            if "tests" in p.relative_to(PKG).parts or p.name == "guard.py":
                continue
            for n in ast.walk(ast.parse(p.read_text())):
                if isinstance(n, ast.Attribute) and n.attr == "LIVE" and getattr(n.value, "id", "") == "Environment":
                    self.fail(f"{p.name}:{n.lineno} referencia Environment.LIVE")


class CliBypassTests(unittest.TestCase):
    def run_cli(self, env_extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("BINANCE_")}
        env.update(env_extra)
        return subprocess.run([sys.executable, "-m", "market_radar.runtime.run_bot", "--testnet"], capture_output=True, text=True,
                              env=env, cwd=str(PKG.parent), timeout=60)

    def test_flag_true_aborts_even_with_testnet_credentials(self):
        r = self.run_cli({"BINANCE_LIVE_ENABLED": "true", "BINANCE_TESTNET_API_KEY": "k", "BINANCE_TESTNET_API_SECRET": "s"})
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("s3", r.stdout + r.stderr)

    def test_production_credentials_alone_do_not_start(self):
        r = self.run_cli({"BINANCE_API_KEY": "real", "BINANCE_API_SECRET": "real"})
        self.assertEqual(r.returncode, 3)
        self.assertNotIn("real", r.stdout.replace("<unset>", "") + r.stderr)

    def test_no_cli_option_enables_live(self):
        r = subprocess.run([sys.executable, "-m", "market_radar.runtime.run_bot", "--live"], capture_output=True, text=True,
                           cwd=str(PKG.parent), timeout=60)
        self.assertNotEqual(r.returncode, 0)


class CredentialLeakTests(unittest.TestCase):
    def capture(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(JsonFormatter())
        lg = logging.getLogger("market_radar.execution.testnet")
        lg.addHandler(h)
        return buf, lg, h

    def test_secret_absent_from_logs_exceptions_and_store_on_failures(self):
        buf, lg, h = self.capture()
        a, _ = adapter([resp(400, {"code": -1102, "msg": f"bad apiKey=key-abc signature=DEADBEEF secret {SECRET}"}),
                        TransportError(f"conn failed https://x/y?signature=DEADBEEF&apiKey=key-abc")])
        store = AuditStore()
        try:
            with self.assertRaises(Exception) as c1:
                a.get_balance()
            store.append("X", err=str(c1.exception))
            with self.assertRaises(OrderOutcomeUnknown) as c2:
                a.place_market("BTCUSDT", "BUY", __import__("decimal").Decimal(1), "cid")
            store.append("Y", err=str(c2.exception))
        finally:
            lg.removeHandler(h)
        blob = buf.getvalue() + json.dumps([e["payload"] for e in store.events()])
        for leak in ("DEADBEEF", "key-abc"):
            self.assertNotIn(leak, blob)
        self.assertNotIn(SECRET, blob)

    def test_credentials_object_is_not_serialisable_by_accident(self):
        import pickle
        for fn in (repr, str, lambda c: f"{c}", lambda c: "%s %r" % (c, c), lambda c: json.dumps({"c": c}, default=str)):
            out = fn(CREDS)
            self.assertNotIn(SECRET, out)
            self.assertNotIn("key-abc", out)
        with self.assertRaises(Exception):
            json.dumps(CREDS)                    # no es JSON-serializable por defecto

    def test_signature_and_key_never_in_url_or_adapter_repr(self):
        a, t = adapter([resp(body=[])])
        a.get_positions()
        self.assertNotIn(SECRET, t.calls[0][1])
        self.assertNotIn(SECRET, repr(vars(a)).replace(repr(CREDS), ""))

    def test_no_secret_like_literals_or_env_files_tracked(self):
        files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, cwd=str(PKG.parent)).stdout.split()
        for f in files:
            self.assertFalse(f.endswith((".env", ".pem", ".key", ".sqlite3", ".db")), f)
        import re
        pat = re.compile(r"""(?i)(api[_-]?secret|api[_-]?key|secret)["']?\s*[:=]\s*["'][A-Za-z0-9]{32,}["']""")
        for f in files:
            if f.startswith("market_radar/") and f.endswith(".py"):
                self.assertIsNone(pat.search((PKG.parent / f).read_text()), f)


class DuplicateOrderBypassTests(unittest.TestCase):
    def test_concurrent_submissions_of_same_signal_open_one_position(self):
        ex = SimExchange(10_000.0, start_ms=NOW)
        ex.set_price("BTCUSDT", 50_000.0)
        om = OrderManager(ex, AuditStore(), RiskManager(), lambda s: INST, clock_ms=lambda: NOW, sleep=lambda s: None)
        out = []
        ts = [threading.Thread(target=lambda: out.append(om.submit(sig(), 50_000.0).status)) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(out.count("OPEN"), 1, out)
        self.assertEqual(len([f for f in ex.fills if f.side == "BUY"]), 1)

    def test_same_breakout_different_instance_or_restart_cannot_reenter(self):
        store = AuditStore()
        for _ in range(2):          # "reinicio": nuevo OrderManager/exchange nuevo sobre el mismo almacén
            ex = SimExchange(10_000.0, start_ms=NOW)
            ex.set_price("BTCUSDT", 50_000.0)
            om = OrderManager(ex, store, RiskManager(), lambda s: INST, clock_ms=lambda: NOW, sleep=lambda s: None)
            r = om.submit(sig(), 50_000.0)
        self.assertEqual(r.status, "DUPLICATE")
        self.assertEqual(ex.fills, [])


if __name__ == "__main__":
    unittest.main()
