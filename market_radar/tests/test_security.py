import ast
import io
import logging
import os
import unittest
from pathlib import Path
from unittest import mock

from market_radar import config
from market_radar.config import LiveTradingForbidden, Settings, load_settings
from market_radar.connectors.binance.rest import ALLOWED_PATHS, BinanceUSDMPublicClient
from market_radar.connectors.binance.tradfi import TradFiNotAvailable, TradFiPerpsAdapter
from market_radar.connectors.binance.ws_client import MarketStream
from market_radar.logging_utils import JsonFormatter, REDACTED, redact

from .helpers import FakeTransport, fixture, ok

PKG = Path(__file__).resolve().parents[1]
# Garantía de solo lectura: aplica a todo salvo la capa de ejecución (testnet/paper), que desde la fase F existe de forma
# deliberada y está protegida por la barrera central (ver test_execution.py y execution/guard.py).
EXECUTION_DIR = "execution"
# paper/sim_exchange.py es un exchange simulado en memoria (sin red ni credenciales).
SOURCES = [p for p in PKG.rglob("*.py")
           if not {"tests", EXECUTION_DIR} & set(p.relative_to(PKG).parts) and p.name != "sim_exchange.py"]


class LiveFlagTests(unittest.TestCase):
    def test_default_and_false_ok(self):
        self.assertFalse(load_settings({}).live_enabled)
        self.assertFalse(load_settings({"BINANCE_LIVE_ENABLED": "false"}).live_enabled)
        self.assertFalse(load_settings({"BINANCE_LIVE_ENABLED": " FALSE "}).live_enabled)
        self.assertEqual(load_settings({}).execution_mode, "PAPER")

    def test_any_other_value_is_fatal(self):
        for v in ("true", "TRUE", "1", "yes", "", "0", "enabled"):
            with self.assertRaises(LiveTradingForbidden, msg=v):
                load_settings({"BINANCE_LIVE_ENABLED": v})

    def test_live_cannot_be_forced_through_settings(self):
        with self.assertRaises(TypeError):
            Settings(live_enabled=True)  # type: ignore[call-arg]
        with self.assertRaises(AttributeError):
            Settings().live_enabled = True  # type: ignore[misc]

    def test_only_official_public_hosts(self):
        for kw in ({"rest_base_url": "http://fapi.binance.com"}, {"rest_base_url": "https://evil.example.com"},
                   {"ws_base_url": "ws://fstream.binance.com"}, {"ws_base_url": "wss://evil.example.com"}):
            with self.assertRaises(LiveTradingForbidden):
                Settings(**kw)

    def test_connectors_refuse_to_start_if_live_flag_set_later(self):
        with mock.patch.dict(os.environ, {"BINANCE_LIVE_ENABLED": "true"}):
            with self.assertRaises(LiveTradingForbidden):
                BinanceUSDMPublicClient()
            with self.assertRaises(LiveTradingForbidden):
                MarketStream(["btcusdt@aggTrade"], lambda e: None)

    def test_config_never_reads_api_keys(self):
        src = (PKG / "config.py").read_text()
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith(("#",)))
        tree = ast.parse(code)
        strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value.isupper() and "_" in n.value}
        self.assertFalse({s for s in strings if "API_KEY" in s or "SECRET" in s}, strings)


class NoSecretsInLogsTests(unittest.TestCase):
    def test_redact(self):
        r = redact({"apiKey": "AAA", "X-MBX-APIKEY": "BBB", "nested": {"signature": "CCC"}, "ok": "v",
                    "url": "https://x/y?symbol=A&signature=DEADBEEF&api_key=K1"})
        self.assertEqual(r["apiKey"], REDACTED)
        self.assertEqual(r["nested"]["signature"], REDACTED)
        self.assertNotIn("DEADBEEF", r["url"])
        self.assertNotIn("K1", r["url"])
        self.assertEqual(r["ok"], "v")

    def test_client_logs_do_not_contain_env_credentials(self):
        secret = "SENTINEL_SECRET_VALUE_123"
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(JsonFormatter())
        lg = logging.getLogger("market_radar.binance.rest")
        lg.addHandler(h)
        try:
            with mock.patch.dict(os.environ, {"BINANCE_API_KEY": secret, "BINANCE_API_SECRET": secret}):
                c = BinanceUSDMPublicClient(Settings(), transport=FakeTransport([ok({}), ok(fixture("premium_index.json"))]))
                c.ping()
                c.mark_price("BTCUSDT")
        finally:
            lg.removeHandler(h)
        out = buf.getvalue()
        self.assertIn("http_response", out)
        self.assertNotIn(secret, out)

    def test_formatter_redacts_extra_fields(self):
        rec = logging.LogRecord("x", 20, "f", 1, "evt", None, None)
        rec.fields = {"token": "ZZZ", "n": 1}
        self.assertNotIn("ZZZ", JsonFormatter().format(rec))


class ReadOnlyGuaranteeTests(unittest.TestCase):
    FORBIDDEN_SUBSTRINGS = ("/fapi/v1/order", "/fapi/v1/batchOrders", "/fapi/v1/allOpenOrders", "/fapi/v1/leverage",
                            "/fapi/v1/marginType", "/fapi/v1/positionMargin", "/fapi/v1/listenKey", "/fapi/v2/account",
                            "/fapi/v2/balance", "/fapi/v2/positionRisk", "/fapi/v3/", "/sapi/", "withdraw", "/transfer",
                            "X-MBX-APIKEY", "signature=", "newOrder")

    def test_no_order_account_or_transfer_endpoints_in_source(self):
        self.assertTrue(SOURCES)
        for p in SOURCES:
            text = p.read_text()
            for bad in self.FORBIDDEN_SUBSTRINGS:
                self.assertNotIn(bad, text, f"{p.name} contiene {bad!r}")

    def test_allowlist_is_market_data_only(self):
        for path in ALLOWED_PATHS:
            self.assertTrue(path.startswith(("/fapi/v1/", "/futures/data/")), path)
            for bad in ("order", "account", "listenKey", "leverage", "position", "balance", "transfer", "withdraw",
                        "income", "userTrades"):
                self.assertNotIn(bad.lower(), path.lower(), path)

    def test_no_signing_or_trading_functions(self):
        banned_imports = {"hmac", "hashlib", "radar"}
        banned_names = ("place_order", "new_order", "send_order", "cancel_order", "withdraw", "transfer", "sign")
        for p in SOURCES:
            tree = ast.parse(p.read_text())
            # protocol.py usa hashlib únicamente para el SHA-256 del bloqueo OOS (sin hmac, sin firma, sin red)
            allowed = {"hashlib"} if p.name == "protocol.py" else set()
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        self.assertNotIn(a.name.split(".")[0], banned_imports - allowed, f"{p.name} importa {a.name}")
                if isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    self.assertNotIn(n.module.split(".")[0], banned_imports - allowed, f"{p.name} importa {n.module}")
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = n.name.lower()
                    for b in banned_names:
                        self.assertFalse(name == b or name.startswith(b + "_") or name.endswith("_" + b),
                                         f"{p.name}:{n.name}")

    def test_client_only_issues_get_and_has_no_auth_headers(self):
        text = (PKG / "connectors/binance/rest.py").read_text()
        self.assertIn('method="GET"', text)
        for bad in ("POST", "PUT", "DELETE", "Authorization", "X-MBX"):
            self.assertNotIn(bad, text)

    def test_execution_package_is_a_closed_set(self):
        # Ningún módulo de ejecución nuevo puede aparecer sin revisión explícita de este test.
        files = sorted(p.name for p in (PKG / "execution").iterdir() if p.suffix == ".py")
        self.assertEqual(files, ["__init__.py", "adapter.py", "credentials.py", "guard.py", "order_manager.py", "reconciler.py"])
        self.assertNotIn("def ", (PKG / "execution/__init__.py").read_text())

    def test_tradfi_adapter_is_stub(self):
        a = TradFiPerpsAdapter()
        self.assertFalse(a.available)
        with self.assertRaises(TradFiNotAvailable):
            a.list_instruments()
        with self.assertRaises(TradFiNotAvailable):
            a.trading_sessions("TSLAUSDT")

    def test_requirements_isolated_and_minimal(self):
        lines = [l.strip() for l in (PKG / "requirements.txt").read_text().splitlines() if l.strip() and not l.startswith("#")]
        self.assertEqual(lines, ["websockets==17.4"])


if __name__ == "__main__":
    unittest.main()
