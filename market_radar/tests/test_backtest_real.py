import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from market_radar.backtesting import run_real_backtest as R
from market_radar.backtesting.ema20_backtest import BacktestConfig, Ema20Backtester, make_instrument, synthetic_candles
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
            self.assertIn("SUPUESTO", rep["meta"]["cost_basis"])
            self.assertEqual(R.main(args + ["--final-oos"]), 0)
            cfgp.write_text(json.dumps({"strategy": {"min_slope_per_bar": 0.0, "max_wait_candles": 7}}))
            self.assertEqual(R.main(args + ["--final-oos"]), 5)      # parámetros cambiados tras ver OOS: rechazado

    def test_no_data_is_not_executed_and_fabricates_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(R.main(["--data-dir", d, "--out", d + "/o"]), 4)
            self.assertFalse((Path(d) / "o/report.json").exists())


if __name__ == "__main__":
    unittest.main()
