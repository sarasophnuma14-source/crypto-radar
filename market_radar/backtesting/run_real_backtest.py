"""Backtest con históricos REALES de Binance USDⓈ-M (requiere red para --fetch; el resto funciona offline con la caché).

  # 1) descargar (solo endpoints públicos de lectura): velas 3m, funding y reglas/altas/bajas de contratos
  python -m market_radar.backtesting.run_real_backtest --fetch --data-dir bt_data --start 2024-01-01 --end 2025-01-01
  # 2) desarrollo/validación (OOS oculto)
  python -m market_radar.backtesting.run_real_backtest --data-dir bt_data --config bt_config.json --out bt_out
  # 3) UNA vez, con la configuración ya congelada
  python -m market_radar.backtesting.run_real_backtest --data-dir bt_data --config bt_config.json --out bt_out --final-oos

Si no hay datos, el script termina con código 4 y NO inventa resultados.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..domain.models import Candle, Instrument
from .ema20_backtest import Ema20Backtester, full_report, load_csv
from .protocol import OosLocked, config_from_dict, config_hash, reveal_oos

STEP = 180_000


def _ms(s: str) -> int:
    return int(dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def fetch_all(data_dir: Path, start_ms: int, end_ms: int, rest=None, symbols: Optional[List[str]] = None) -> Dict:
    """Descarga todas las perpetuas USDT (incluidas las dadas de baja que Binance aún liste) para evitar sesgo de supervivencia."""
    from ..connectors.binance.rest import BinanceUSDMPublicClient
    from .ema20_backtest import fetch_history
    rest = rest or BinanceUSDMPublicClient()
    info = rest.exchange_info()
    insts = [i for i in info.instruments if i.quote_asset == "USDT" and i.contract_type == "PERPETUAL"]
    if symbols:
        insts = [i for i in insts if i.symbol in symbols]
    data_dir.mkdir(parents=True, exist_ok=True)
    meta = {}
    for i in insts:
        a, b = max(start_ms, i.onboard_ts_ms or start_ms), min(end_ms, i.delivery_ts_ms or end_ms)
        if a >= b:
            continue
        cs = fetch_history(rest, i.symbol, a, b)
        with open(data_dir / f"{i.symbol}.csv", "w", newline="") as f:
            w = csv.writer(f); w.writerow(["open_time_ms", "open", "high", "low", "close", "volume", "quote_volume"])
            w.writerows([c.open_time_ms, c.open, c.high, c.low, c.close, c.volume, c.quote_volume] for c in cs)
        fr, cur = [], a
        while cur < b:
            batch = rest.funding_history(i.symbol, limit=1000, start_ms=cur, end_ms=b)
            if not batch:
                break
            fr += batch
            cur = batch[-1].funding_time_ms + 1
        with open(data_dir / f"{i.symbol}.funding.csv", "w", newline="") as f:
            w = csv.writer(f); w.writerow(["funding_time_ms", "rate"]); w.writerows([[p.funding_time_ms, p.rate] for p in fr])
        meta[i.symbol] = {"onboard_ms": i.onboard_ts_ms, "delivery_ms": i.delivery_ts_ms, "status": i.status,
                          "tick": str(i.tick_size), "step": str(i.step_size), "min_qty": str(i.min_qty),
                          "max_qty": str(i.max_qty), "min_notional": str(i.min_notional)}
    (data_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def load_dir(data_dir: Path):
    from decimal import Decimal as D
    from ..domain.models import Universe
    meta = json.loads((data_dir / "meta.json").read_text()) if (data_dir / "meta.json").exists() else {}
    candles: List[Candle] = []
    insts, funding, spans = {}, {}, {}
    for sym, m in meta.items():
        f = data_dir / f"{sym}.csv"
        if not f.exists():
            continue
        candles += load_csv(str(f), sym)
        insts[sym] = Instrument(sym, sym, "PERPETUAL", m["status"], sym[:-4], "USDT", "USDT", None, None, D(m["tick"]), D(m["step"]),
                                D(m["min_qty"]), D(m["max_qty"]), D(m["min_notional"]), m["onboard_ms"], m["delivery_ms"], None,
                                Universe.CRYPTO_PERP)
        ff = data_dir / f"{sym}.funding.csv"
        if ff.exists():
            with open(ff) as fh:
                funding[sym] = [(int(r["funding_time_ms"]), float(r["rate"])) for r in csv.DictReader(fh)]
        spans[sym] = (m["onboard_ms"] or 0, m["delivery_ms"] if m["status"] != "TRADING" else None)
    return candles, insts, funding, spans


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="bt_data")
    ap.add_argument("--out", default="bt_out")
    ap.add_argument("--config")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="2025-01-01")
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--final-oos", action="store_true")
    ap.add_argument("--min-trades", type=int, default=100)
    a = ap.parse_args(argv)
    data_dir, out = Path(a.data_dir), Path(a.out)
    raw = json.loads(Path(a.config).read_text()) if a.config else {}
    cfg = config_from_dict(raw)
    if a.fetch:
        try:
            fetch_all(data_dir, _ms(a.start), _ms(a.end), symbols=a.symbols)
        except Exception as e:     # sin red u otro fallo: no se fabrica nada
            print(f"NO EJECUTADO: fallo de descarga: {type(e).__name__}: {e}", file=sys.stderr)
            return 4
    candles, insts, funding, spans = load_dir(data_dir)
    if not candles:
        print("NO EJECUTADO: no hay datos históricos en", data_dir, file=sys.stderr)
        return 4
    out.mkdir(parents=True, exist_ok=True)
    t_min, t_max = min(c.open_time_ms for c in candles), max(c.close_time_ms for c in candles)
    extra = {"t_min": t_min, "t_max": t_max, "symbols": sorted(insts)}
    if a.final_oos:
        try:
            reveal_oos(str(out / "oos_lock.json"), cfg, extra)
        except OosLocked as e:
            print(f"RECHAZADO: {e}", file=sys.stderr)
            return 5
    bt = Ema20Backtester(insts, cfg, funding, spans)
    trades = bt.run(candles)
    rep = full_report(trades, t_min, t_max, cfg.initial_equity, a.final_oos, a.min_trades)
    rep["meta"] = {"config_hash": config_hash(cfg, extra), "symbols": len(insts), "candles": len(candles), "rejections": bt.rejections,
                   "cost_basis": "MEDIDO: " + str(raw.get("cost_source")) if raw.get("costs_measured") else
                   "SUPUESTO (5 bps comisión, 2 bps slippage por lado, sin medir)",
                   "funding": "incluido" if funding else "NO incluido (sin datos)",
                   "universe": "punto-en-el-tiempo (altas/bajas) + filtro de volumen" if spans else "estático",
                   "survivorship": "Revisar: exchangeInfo solo lista contratos vigentes o recientemente dados de baja"}
    (out / "report.json").write_text(json.dumps(rep, indent=2, default=str))
    print(json.dumps({k: rep[k] for k in ("meta", "overall_metrics")}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
