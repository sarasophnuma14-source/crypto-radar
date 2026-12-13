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
from .protocol import (OosLocked, config_from_dict, cost_basis, data_manifest, lock_components, lock_hash, reveal_oos,
                       verify_lock)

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


FUNDING_PERIOD_MS = 8 * 3_600_000
FUNDING_TOLERANCE_MS = 5 * 60_000


def funding_coverage(trades, funding, symbols) -> Dict:
    """Cobertura REAL del funding: para cada operación se exigen todas las liquidaciones (00/08/16 UTC) que cruza.
    Una liquidación está cubierta si existe un registro de funding de ese símbolo a ±5 min. Se listan los huecos."""
    required = covered = 0
    missing: Dict[str, list] = {}
    traded = set()
    for t in trades:
        traded.add(t.symbol)
        rates = [ft for ft, _ in funding.get(t.symbol, [])]
        k = -(-t.entry_time_ms // FUNDING_PERIOD_MS) * FUNDING_PERIOD_MS
        while k <= t.exit_time_ms:
            required += 1
            if any(abs(ft - k) <= FUNDING_TOLERANCE_MS for ft in rates):
                covered += 1
            else:
                missing.setdefault(t.symbol, []).append({"settlement_ms": k, "signal_id": t.signal_id})
            k += FUNDING_PERIOD_MS
    has_data = sorted(s for s in symbols if funding.get(s))
    if required == 0:
        basis = "NOT_APPLICABLE"      # ninguna operación cruza una liquidación: existir datos no equivale a haberlos aplicado
    elif covered == required:
        basis = "OBSERVED_HISTORICAL"
    else:
        basis = "MIXED" if covered else "NOT_INCLUDED"
    return {"basis": basis, "settlements_required": required, "settlements_covered": covered,
            "symbols_with_data": has_data, "symbols_without_data": sorted(set(symbols) - set(has_data)),
            "symbols_traded": sorted(traded), "symbols_without_trades": sorted(set(symbols) - traded),
            "uncovered": {s: m for s, m in sorted(missing.items())},
            "symbols_with_gaps": sorted(missing)}


def cost_report(cfg, raw, trades, metrics_all, funding, insts) -> Dict:
    """Cada componente de coste se declara por separado: modelo, origen (ASSUMED/MEASURED/OBSERVED) y total aplicado."""
    basis = cost_basis(raw, cfg)
    syms = sorted(insts)
    overrides = {s: b for s, b in cfg.slippage_bps_by_symbol.items() if s in insts}
    slip_measured = basis["slippage"]["basis"] == "MEASURED"
    n_meas = len(overrides) if slip_measured else 0
    slip_basis = ("MEASURED" if syms and n_meas == len(syms) else "MIXED" if n_meas else "ASSUMED")
    slip = {"model": "bps adversos sobre el precio de referencia; MISMO bps en entrada y salida",
            "default_bps_assumed": cfg.risk.slippage_bps, "basis": slip_basis, "source": basis["slippage"]["source"],
            "symbols_measured": sorted(overrides) if slip_measured else [],
            "symbols_assumed": [s for s in syms if not (slip_measured and s in overrides)]}
    cov = funding_coverage(trades, funding, syms)
    comps = {
        "commission": {"model": "taker, por lado (entrada y salida)", "bps_per_side": cfg.risk.taker_fee_bps,
                       "basis": basis["commission"]["basis"], "source": basis["commission"]["source"],
                       "applied_total": metrics_all["fees"]},
        "slippage_entry": {**slip, "applied_total": metrics_all["slippage_entry"]},
        "slippage_exit": {**slip, "applied_total": metrics_all["slippage_exit"]},
        "funding": {"model": "tasas históricas reales aplicadas sobre el nocional (precio de mark aproximado con la apertura de la vela)",
                    **cov, "mark_price_approximation": "apertura de la vela (no mark price real)",
                    "applied_total": metrics_all["funding"]},
    }
    assumed = [k for k, v in comps.items() if v["basis"] in ("ASSUMED", "MIXED", "NOT_INCLUDED")]
    not_applicable = [k for k, v in comps.items() if v["basis"] == "NOT_APPLICABLE"]
    comps["funding"]["approximation"] = "valor aproximado: nocional con la apertura de la vela"
    comps["summary"] = {"assumed_or_missing_components": assumed, "not_applicable_components": not_applicable,
                        "measured_or_observed_components": [k for k, v in comps.items()
                                                            if k != "summary" and k not in assumed and k not in not_applicable],
                        "statement": ("Componentes SUPUESTOS o ausentes: " + ", ".join(assumed)) if assumed else
                        "Todos los componentes aplicables proceden de medición/observación declarada"}
    if not_applicable:
        comps["summary"]["statement"] += "; no aplicables (ninguna operación los cruza): " + ", ".join(not_applicable)
    return comps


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
    ap.add_argument("--pin-lock", default=None, help="hash del candado fijado externamente; exige coincidencia")
    a = ap.parse_args(argv)
    data_dir, out = Path(a.data_dir), Path(a.out)
    lock_path = str(out / "oos_lock.json")
    try:
        raw = json.loads(Path(a.config).read_text()) if a.config else {}
        cfg = config_from_dict(raw)
    except (ValueError, TypeError, OSError) as e:
        print(f"CONFIGURACIÓN INVÁLIDA: {e}", file=sys.stderr)
        return 2
    if a.fetch:
        if os.path.exists(lock_path):
            print("RECHAZADO: el OOS ya fue revelado; no se pueden volver a descargar/alterar los datos.", file=sys.stderr)
            return 5
        try:
            fetch_all(data_dir, _ms(a.start), _ms(a.end), symbols=a.symbols)
        except Exception as e:     # sin red u otro fallo: no se fabrica nada
            print(f"NO EJECUTADO: fallo de descarga: {type(e).__name__}: {e}", file=sys.stderr)
            return 4
    if not data_dir.is_dir():
        print("NO EJECUTADO: no hay datos históricos en", data_dir, file=sys.stderr)
        return 4
    manifest = data_manifest(data_dir)
    candles, insts, funding, spans = load_dir(data_dir)
    if not candles:
        print("NO EJECUTADO: no hay datos históricos en", data_dir, file=sys.stderr)
        return 4
    out.mkdir(parents=True, exist_ok=True)
    t_min, t_max = min(c.open_time_ms for c in candles), max(c.close_time_ms for c in candles)
    extra = {"t_min": t_min, "t_max": t_max, "symbols": sorted(insts), "fetch_start": a.start, "fetch_end": a.end,
             "min_trades": a.min_trades, "segments": {"fractions": [0.6, 0.2, 0.2], "walk_forward_windows": 4},
             "cost_basis": cost_basis(raw, cfg), "protocol": 2}
    try:
        comp = lock_components(cfg, raw, manifest, extra)
        locked = verify_lock(lock_path, comp, a.pin_lock)           # con candado existente TODA ejecución debe coincidir
        if a.final_oos:
            locked = reveal_oos(lock_path, cfg, extra, raw, manifest, a.pin_lock)
    except OosLocked as e:
        print(f"RECHAZADO: {e}", file=sys.stderr)
        return 5
    bt = Ema20Backtester(insts, cfg, funding, spans)
    trades = bt.run(candles)
    try:                                                           # los datos no pueden cambiar durante la ejecución
        if data_manifest(data_dir) != manifest:
            raise OosLocked("los archivos de datos cambiaron durante la ejecución")
    except OosLocked as e:
        print(f"RECHAZADO: {e}", file=sys.stderr)
        return 5
    rep = full_report(trades, t_min, t_max, cfg.initial_equity, a.final_oos, a.min_trades)
    rep["meta"] = {"lock_hash": lock_hash(comp), "oos_lock": "registrado" if locked else "no revelado", "symbols": len(insts),
                   "candles": len(candles), "data_files": len(manifest), "rejections": bt.rejections,
                   "costs": cost_report(cfg, raw, trades, rep["overall_metrics"], funding, insts),
                   "universe": "punto-en-el-tiempo (altas/bajas) + filtro de volumen" if spans else "estático",
                   "survivorship": "Revisar: exchangeInfo solo lista contratos vigentes o recientemente dados de baja"}
    (out / "report.json").write_text(json.dumps(rep, indent=2, default=str))
    print(json.dumps({k: rep[k] for k in ("meta", "overall_metrics")}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
