"""CLI del backtest EMA20 Retest. Uso:
  python -m market_radar.backtesting.run_ema20 --synthetic 8 --bars 20000
  python -m market_radar.backtesting.run_ema20 --csv BTCUSDT=btc.csv --csv ETHUSDT=eth.csv
El tramo OOS solo se muestra con --final-oos (una única vez, con parámetros ya fijados).
"""
from __future__ import annotations

import argparse
import json

from .ema20_backtest import (BacktestConfig, Ema20Backtester, full_report, load_csv, make_instrument, synthetic_candles)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--synthetic", type=int, default=0, help="n.º de símbolos sintéticos (NO son datos de mercado)")
    ap.add_argument("--bars", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--csv", action="append", default=[], metavar="SYMBOL=ruta")
    ap.add_argument("--final-oos", action="store_true", help="revela el tramo fuera de muestra (usar una sola vez)")
    ap.add_argument("--min-trades", type=int, default=100)
    a = ap.parse_args(argv)
    candles, syms = [], []
    for i in range(a.synthetic):
        s = f"SYN{i}USDT"
        syms.append(s)
        candles += synthetic_candles(s, a.bars, a.seed + i)
    for spec in a.csv:
        s, path = spec.split("=", 1)
        syms.append(s)
        candles += load_csv(path, s)
    if not candles:
        ap.error("indica --synthetic N o --csv SYMBOL=ruta")
    bt = Ema20Backtester({s: make_instrument(s) for s in syms}, BacktestConfig())
    trades = bt.run(candles)
    t_min, t_max = min(c.open_time_ms for c in candles), max(c.close_time_ms for c in candles)
    rep = full_report(trades, t_min, t_max, bt.cfg.initial_equity, a.final_oos, a.min_trades)
    rep["rejections"] = bt.rejections
    rep["data_source"] = "SINTÉTICO (no es mercado: no implica ninguna ventaja)" if a.synthetic and not a.csv else "CSV"
    print(json.dumps(rep, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
