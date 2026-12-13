import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from market_radar.backtesting import run_real_backtest as R
from market_radar.backtesting.ema20_backtest import BacktestConfig, Ema20Backtester, make_instrument, metrics, synthetic_candles
from market_radar.backtesting.protocol import OosLocked, config_from_dict, config_hash, reveal_oos
from market_radar.domain.models import FundingRatePoint
from market_radar.strategies.ema20_retest import Ema20Params

from .ema20_fixtures import S, long_signal_candles, mk

CFG = BacktestConfig(strategy=Ema20Params(min_slope_per_bar=0.0))
INST = {"BTCUSDT": make_instrument("BTCUSDT")}


def one_trade(funding=None, lifespans=None, cfg=CFG, extra=None):
    base = long_signal_candles()
    o = base[-1].close
    cs = base + (extra if extra is not None else [mk(len(base), o, o + 50, o - 50, o)])
    bt = Ema20Backtester(INST, cfg, funding, lifespans)
    bt.run(cs)
    return bt, base


class FundingTests(unittest.TestCase):
    def test_long_pays_positive_funding_and_receives_negative(self):
        base = long_signal_candles(); n = len(base); ft = n * S + 1000
        none, _ = one_trade()
        pay, _ = one_trade({"BTCUSDT": [(ft, 0.01)]})
        rec, _ = one_trade({"BTCUSDT": [(ft, -0.01)]})
        t0, tp, tr = none.trades[0], pay.trades[0], rec.trades[0]
        expected = 0.01 * t0.qty * base[-1].close          # apertura de la vela de entrada ≈ cierre previo
        self.assertAlmostEqual(tp.funding, -expected, delta=expected * 0.01)
        self.assertAlmostEqual(tr.funding, +expected, delta=expected * 0.01)
        self.assertAlmostEqual(tp.net_pnl, t0.net_pnl + tp.funding, places=6)
        self.assertEqual(t0.funding, 0.0)

    def test_funding_before_entry_is_ignored(self):
        base = long_signal_candles()
        bt, _ = one_trade({"BTCUSDT": [(len(base) * S - 5 * S, 0.05)]})
        self.assertEqual(bt.trades[0].funding, 0.0)


class UniverseTests(unittest.TestCase):
    def test_no_trading_before_listing(self):
        base = long_signal_candles()
        bt, _ = one_trade(lifespans={"BTCUSDT": (10 ** 12, None)})
        self.assertEqual(bt.trades, [])

    def test_delisting_closes_open_position_at_last_price(self):
        base = long_signal_candles(); n = len(base); o = base[-1].close
        quiet = [mk(n + k, o, o + 0.01, o - 0.01, o) for k in range(6)]
        bt, _ = one_trade(lifespans={"BTCUSDT": (0, (n + 3) * S)}, extra=quiet)
        self.assertEqual(bt.trades[0].exit_reason, "DELISTED")
        self.assertEqual(len(bt.trades), 1)

    def test_liquidity_gate_uses_only_past_volume(self):
        cfg = replace(CFG, min_quote_volume_24h=1e12)
        bt, _ = one_trade(cfg=cfg)
        self.assertEqual(bt.trades, [])
        self.assertGreaterEqual(bt.rejections.get("LOW_LIQUIDITY_AT_SIGNAL", 0), 1)

    def test_measured_slippage_override_changes_costs(self):
        lo, _ = one_trade(cfg=replace(CFG, slippage_bps_by_symbol={"BTCUSDT": 0.0}))
        hi, _ = one_trade(cfg=replace(CFG, slippage_bps_by_symbol={"BTCUSDT": 20.0}))
        self.assertLess(lo.trades[0].slippage, hi.trades[0].slippage)
        self.assertLess(hi.trades[0].qty, lo.trades[0].qty)               # más slippage -> el 1 % se reparte en menos cantidad
        self.assertLessEqual(-hi.trades[0].net_pnl, 100.0 + 1e-6)


class ProtocolTests(unittest.TestCase):
    def test_oos_lock_rejects_changed_parameters(self):
        with tempfile.TemporaryDirectory() as d:
            lock = str(Path(d) / "lock.json")
            reveal_oos(lock, CFG)
            reveal_oos(lock, CFG)                                    # misma configuración: reproducible
            changed = replace(CFG, strategy=Ema20Params(min_slope_per_bar=0.0, max_wait_candles=8))
            with self.assertRaises(OosLocked):
                reveal_oos(lock, changed)
            with self.assertRaises(OosLocked):
                reveal_oos(lock, CFG, {"symbols": ["OTRO"]})         # distinto universo/datos también cuenta

    def test_unknown_config_keys_rejected_and_hash_stable(self):
        with self.assertRaises(ValueError):
            config_from_dict({"strategi": {}})
        self.assertEqual(config_hash(CFG), config_hash(config_from_dict({"strategy": {"min_slope_per_bar": 0.0}})))
        with self.assertRaises(Exception):
            config_from_dict({"risk": {"risk_per_trade": 0.05}})     # el tope del 1 % se mantiene en backtests


class FakeRest:
    """Cliente REST falso (sin red) para probar descarga -> caché -> carga -> ejecución."""
    def __init__(self, cs):
        self.cs = cs

    def exchange_info(self):
        from market_radar.domain.models import ExchangeInfo
        i = make_instrument("BTCUSDT")
        return ExchangeInfo(1, (), (replace(i, onboard_ts_ms=0, delivery_ts_ms=None),))

    def klines(self, symbol, interval, limit=500, start_ms=None, end_ms=None):
        return [c for c in self.cs if start_ms <= c.open_time_ms < end_ms][:limit]

    def funding_history(self, symbol, limit=100, start_ms=None, end_ms=None):
        return [FundingRatePoint(symbol, 10 * S, 0.0001, None)] if start_ms <= 10 * S < end_ms else []


class RunnerTests(unittest.TestCase):
    def test_fetch_cache_load_roundtrip_and_oos_gate(self):
        cs = synthetic_candles("BTCUSDT", 6000, 11, price=100.0)
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data"
            R.fetch_all(data, 0, 6000 * S, rest=FakeRest(cs))
            candles, insts, funding, spans = R.load_dir(data)
            self.assertEqual(len(candles), 6000)
            self.assertEqual(funding["BTCUSDT"], [(10 * S, 0.0001)])
            self.assertEqual(candles[5].close, cs[5].close)
            cfgp = Path(d) / "c.json"; cfgp.write_text(json.dumps({"strategy": {"min_slope_per_bar": 0.0}}))
            args = ["--data-dir", str(data), "--out", str(Path(d) / "o"), "--config", str(cfgp)]
            self.assertEqual(R.main(args), 0)
            rep = json.loads((Path(d) / "o/report.json").read_text())
            self.assertIsInstance(rep["oos"], str)                   # OCULTO por defecto
            self.assertEqual(rep["meta"]["costs"]["commission"]["basis"], "ASSUMED")
            self.assertEqual(R.main(args + ["--final-oos"]), 0)
            cfgp.write_text(json.dumps({"strategy": {"min_slope_per_bar": 0.0, "max_wait_candles": 7}}))
            self.assertEqual(R.main(args + ["--final-oos"]), 5)      # parámetros cambiados tras ver OOS: rechazado

    def test_no_data_is_not_executed_and_fabricates_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(R.main(["--data-dir", d, "--out", d + "/o"]), 4)
            self.assertFalse((Path(d) / "o/report.json").exists())


class OosDataLockTests(unittest.TestCase):
    """El candado OOS queda vinculado a datos, funding, metadatos y configuración (auditoría P0-3)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.data, self.out, self.cfgp = d / "data", d / "o", d / "c.json"
        R.fetch_all(self.data, 0, 6000 * S, rest=FakeRest(synthetic_candles("BTCUSDT", 6000, 11, price=100.0)))
        self.raw = {"strategy": {"min_slope_per_bar": 0.0}}
        self.cfgp.write_text(json.dumps(self.raw))
        self.args = ["--data-dir", str(self.data), "--out", str(self.out), "--config", str(self.cfgp)]
        self.assertEqual(self.run_quiet(["--final-oos"]), 0)          # datos sintéticos: solo valida el mecanismo
        (self.out / "report.json").unlink()

    def tearDown(self):
        self.tmp.cleanup()

    def run_quiet(self, extra=()):
        with contextlib.redirect_stdout(io.StringIO()):
            return R.main(self.args + list(extra))

    def assertRejected(self, extra=()):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = R.main(self.args + list(extra))
        self.assertEqual(rc, 5)
        self.assertEqual(buf.getvalue(), "")                             # no se muestran resultados
        self.assertFalse((self.out / "report.json").exists())

    def test_same_data_and_config_still_reproducible(self):
        self.assertEqual(self.run_quiet(["--final-oos"]), 0)

    def test_replaced_candle_file_invalidates(self):
        f = self.data / "BTCUSDT.csv"
        f.write_text(f.read_text() + "\n")
        self.assertRejected(); self.assertRejected(["--final-oos"])

    def test_modified_funding_invalidates(self):
        f = next(self.data.glob("*.funding.csv"))
        f.write_text(f.read_text().replace("0.0001", "0.0009"))
        self.assertRejected()

    def test_modified_meta_invalidates(self):
        f = self.data / "meta.json"
        m = json.loads(f.read_text()); m["tampered"] = 1
        f.write_text(json.dumps(m))
        self.assertRejected()

    def test_added_data_file_invalidates(self):
        (self.data / "ETHUSDT.csv").write_text((self.data / "BTCUSDT.csv").read_text())
        self.assertRejected()

    def test_config_change_including_costs_invalidates(self):
        self.cfgp.write_text(json.dumps({"strategy": {"min_slope_per_bar": 0.0}, "risk": {"taker_fee_bps": 1.0}}))
        self.assertRejected()
        self.cfgp.write_text(json.dumps({**self.raw, "cost_basis": {"commission": {"basis": "MEASURED", "source": "x"}}}))
        self.assertRejected()

    def test_fetch_refused_after_lock_and_pin_enforced(self):
        self.assertRejected(["--fetch"])
        self.assertEqual(self.run_quiet(["--pin-lock", "0" * 64]), 5)

    def test_tampered_lock_file_rejected(self):
        lp = self.out / "oos_lock.json"
        lk = json.loads(lp.read_text()); lk["components"]["data_manifest"]["BTCUSDT.csv"] = "0" * 64
        lp.write_text(json.dumps(lk))
        self.assertRejected()


class CostTransparencyTests(unittest.TestCase):
    """Cada componente de coste se etiqueta por separado (auditoría P1-4)."""

    def report(self, raw):
        cfg = config_from_dict(raw)
        bt, _ = one_trade(cfg=cfg)
        m = metrics(bt.trades, cfg.initial_equity)
        return R.cost_report(cfg, raw, bt.trades, m, {}, INST)

    def test_slippage_measured_does_not_label_commission_measured(self):
        raw = {"slippage_bps_by_symbol": {"BTCUSDT": 3.0},
               "cost_basis": {"slippage": {"basis": "MEASURED", "source": "libro de órdenes testnet 2024-01"}}}
        c = self.report(raw)
        self.assertEqual(c["slippage_entry"]["basis"], "MEASURED")
        self.assertEqual(c["slippage_exit"]["basis"], "MEASURED")
        self.assertEqual(c["commission"]["basis"], "ASSUMED")
        self.assertEqual(c["funding"]["basis"], "NOT_APPLICABLE")       # la operación no cruza ninguna liquidación
        self.assertIn("commission", c["summary"]["assumed_or_missing_components"])
        self.assertIn("slippage_entry", c["summary"]["measured_or_observed_components"])

    def test_default_everything_assumed_and_split_entry_exit(self):
        c = self.report({})
        self.assertEqual(c["slippage_entry"]["basis"], "ASSUMED")
        self.assertGreater(c["slippage_entry"]["applied_total"], 0)
        self.assertGreater(c["slippage_exit"]["applied_total"], 0)

    def test_measured_requires_source_and_values(self):
        with self.assertRaises(ValueError):
            config_from_dict({"cost_basis": {"commission": {"basis": "MEASURED"}}})
        with self.assertRaises(ValueError):
            config_from_dict({"cost_basis": {"slippage": {"basis": "MEASURED", "source": "x"}}})


class FundingCoverageTests(unittest.TestCase):
    """P1-8: OBSERVED_HISTORICAL solo con cobertura completa de las liquidaciones que cruza cada operación."""
    H = 3_600_000
    P = 8 * 3_600_000

    def tr(self, sym, a, b, sid="s"):
        from types import SimpleNamespace
        return SimpleNamespace(symbol=sym, entry_time_ms=a, exit_time_ms=b, signal_id=sid + sym)

    def cov(self, trades, funding, syms=("AAAUSDT", "BBBUSDT")):
        return R.funding_coverage(trades, funding, list(syms))

    def test_full_coverage(self):
        c = self.cov([self.tr("AAAUSDT", self.P - self.H, 2 * self.P + self.H)], {"AAAUSDT": [(self.P, 1e-4), (2 * self.P + 5, 1e-4)]}, ["AAAUSDT"])
        self.assertEqual((c["basis"], c["settlements_required"], c["settlements_covered"]), ("OBSERVED_HISTORICAL", 2, 2))
        self.assertEqual(c["uncovered"], {})

    def test_partial_coverage_is_mixed_and_lists_gaps(self):
        tr = [self.tr("AAAUSDT", self.P - self.H, self.P + self.H), self.tr("BBBUSDT", self.P - self.H, self.P + self.H)]
        c = self.cov(tr, {"AAAUSDT": [(self.P, 1e-4)]})
        self.assertEqual(c["basis"], "MIXED")
        self.assertEqual(c["symbols_with_gaps"], ["BBBUSDT"])
        self.assertEqual(c["uncovered"]["BBBUSDT"][0]["settlement_ms"], self.P)
        self.assertEqual(c["symbols_without_data"], ["BBBUSDT"])

    def test_no_coverage_is_not_included(self):
        c = self.cov([self.tr("AAAUSDT", self.P - self.H, self.P + self.H)], {})
        self.assertEqual(c["basis"], "NOT_INCLUDED")
        self.assertEqual(c["settlements_covered"], 0)

    def test_symbols_without_trades_do_not_degrade_coverage(self):
        c = self.cov([self.tr("AAAUSDT", self.P - self.H, self.P + self.H)], {"AAAUSDT": [(self.P, 1e-4)]})
        self.assertEqual(c["basis"], "OBSERVED_HISTORICAL")
        self.assertEqual(c["symbols_without_trades"], ["BBBUSDT"])
        self.assertEqual(c["uncovered"], {})

    def test_incomplete_funding_for_a_long_open_trade(self):
        # la operación cruza 3 liquidaciones y el histórico solo tiene la primera
        c = self.cov([self.tr("AAAUSDT", self.P - self.H, 3 * self.P + self.H)], {"AAAUSDT": [(self.P, 1e-4)]}, ["AAAUSDT"])
        self.assertEqual((c["basis"], c["settlements_required"], c["settlements_covered"]), ("MIXED", 3, 1))
        self.assertEqual([m["settlement_ms"] for m in c["uncovered"]["AAAUSDT"]], [2 * self.P, 3 * self.P])

    def test_trade_between_settlements_needs_none_and_report_keeps_approximation_note(self):
        c = self.cov([self.tr("AAAUSDT", self.P + self.H, self.P + 2 * self.H)], {}, ["AAAUSDT"])
        self.assertEqual(c["settlements_required"], 0)
        raw = {}
        cfg = config_from_dict(raw)
        bt, _ = one_trade(cfg=cfg)
        rep = R.cost_report(cfg, raw, bt.trades, metrics(bt.trades, cfg.initial_equity), {"BTCUSDT": [(1, 1e-4)]}, INST)
        self.assertIn("apertura de la vela", rep["funding"]["mark_price_approximation"])
        self.assertEqual(rep["funding"]["basis"], "NOT_APPLICABLE")     # hay registros históricos pero no se aplicó ninguno
        self.assertEqual(rep["summary"]["not_applicable_components"], ["funding"])
        self.assertNotIn("funding", rep["summary"]["measured_or_observed_components"])
        self.assertNotIn("funding", rep["summary"]["assumed_or_missing_components"])
        self.assertEqual(rep["funding"]["applied_total"], 0.0)          # el PnL no se toca

    def test_not_applicable_without_data_and_with_data_and_multi_symbol(self):
        t = [self.tr("AAAUSDT", self.P + self.H, self.P + 2 * self.H)]
        self.assertEqual(self.cov(t, {})["basis"], "NOT_APPLICABLE")
        self.assertEqual(self.cov(t, {"AAAUSDT": [(self.P, 1e-4)], "BBBUSDT": [(self.P, 1e-4)]})["basis"], "NOT_APPLICABLE")
        self.assertEqual(self.cov([], {"AAAUSDT": [(self.P, 1e-4)]})["basis"], "NOT_APPLICABLE")   # sin operaciones
        multi = [self.tr("AAAUSDT", self.P - self.H, self.P + self.H)]                          # BBB sin operaciones ni datos
        c = self.cov(multi, {"AAAUSDT": [(self.P, 1e-4)]})
        self.assertEqual((c["basis"], c["symbols_without_trades"]), ("OBSERVED_HISTORICAL", ["BBBUSDT"]))
        self.assertEqual(self.cov(multi, {})["basis"], "NOT_INCLUDED")                          # aplicable pero sin datos

    def test_report_not_fully_observed_when_other_symbol_has_no_data(self):
        raw = {}
        cfg = config_from_dict(raw)
        bt, _ = one_trade(cfg=cfg)
        # una operación real del backtest que dura menos de una liquidación + una cobertura inexistente: nunca "totalmente observado"
        t = bt.trades[0]
        c = R.funding_coverage([self.tr("BTCUSDT", 0, 2 * self.P)], {"BTCUSDT": [(self.P, 1e-4)]}, ["BTCUSDT"])
        self.assertNotEqual(c["basis"], "OBSERVED_HISTORICAL")
        self.assertIn("funding", R.cost_report(cfg, raw, [self.tr("BTCUSDT", 0, 2 * self.P)],
                                               metrics(bt.trades, cfg.initial_equity), {"BTCUSDT": [(self.P, 1e-4)]}, INST)["summary"]["assumed_or_missing_components"])


if __name__ == "__main__":
    unittest.main()
