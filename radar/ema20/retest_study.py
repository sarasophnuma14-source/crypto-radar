"""Backtest de EMA20 RETEST — CORE con velas reales (research/ema20_3m/PREREGISTRO_RETEST.md).

Una sola corrida, sin elegir nada: periodo de desarrollo y periodo reservado, cuatro escenarios de costes, todo y solo LONG.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from radar.ema20 import data as D, retest as R, strategy as S, study as St

SCENARIOS = ("base", "bnb", "estres", "futuros")
FUT_FEE = 0.0005


def cost(sym, scen):
    if scen == "futuros":
        return FUT_FEE + S.SLIP.get(sym, S.SLIP_DEFAULT)
    return S.cost_per_side(sym, scen)


def extra(trades):
    n = len(trades)
    if not n:
        return {}
    risk = sorted(t["risk_pct"] for t in trades)
    return {"riesgo_mediano_pct": round(risk[n // 2], 4),
            "acierto_bruto_pct": round(sum(1 for t in trades if t["gross"] > 0) / n * 100, 1),
            "r_bruto_medio": round(sum(t["r_gross"] for t in trades) / n, 3),
            "objetivos_pct": round(sum(1 for t in trades if t["why"] == "objetivo") / n * 100, 1),
            "duracion_media_velas": round(sum(t["bars"] for t in trades) / n, 1)}


def run_period(symbols, cache, a, b, warm_from):
    """Corre el motor desde warm_from y cuenta las operaciones que entran en [a, b)."""
    out = {}
    bars = {s: D.load(s, warm_from, b, cache) for s in symbols}
    a_ms, b_ms = St.month_ms(a), St.month_ms(St.add_months(b, 1))
    for scen in SCENARIOS:
        res, stats = {}, {}
        for s in symbols:
            res[s], stats[s] = R.backtest(bars[s], cost(s, scen), a_ms, b_ms)
        for name, keep in (("todo", None), ("solo_long", "LONG"), ("solo_short", "SHORT")):
            tb = {s: [t for t in trs if keep is None or t["dir"] == keep] for s, trs in res.items()}
            summ = St.port_summary(tb)
            summ.update(extra([t for v in tb.values() for t in v]))
            out[f"{scen}_{name}"] = summ
        if scen == "base":
            out["contadores"] = {s: stats[s] for s in symbols}
    return out


def verdict(dev, hold):
    h, hs = hold["base_todo"], hold["estres_todo"]
    hr, sr = h["retorno_neto_pct"], hs["retorno_neto_pct"]
    crit = {"desarrollo_positivo": dev["base_todo"]["retorno_neto_pct"] > 0,
            "reservado_positivo": hr > 0,
            "factor_beneficio_reservado_>=_1.10": (h.get("factor_beneficio") or 0) >= 1.10,
            "t_stat_reservado_>=_2": (h.get("t_stat") or -99) >= 2,
            "aguanta_costes_de_estres": hr > 0 and (sr > 0 or abs(sr) <= hr / 2),
            "positiva_en_>=_3_pares": h.get("pares_positivos", 0) >= 3}
    return ("RENTABLE" if all(crit.values()) else "NO RENTABLE"), crit


def run(cache_dir, out_dir, symbols=St.SYMBOLS, download=True, log=print, dev=St.DEV, holdout=St.HOLDOUT):
    t0 = time.time()
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    if download:
        D.download(symbols, dev[0], holdout[1], cache_dir, log)
    log("Desarrollo…")
    d = run_period(symbols, cache_dir, dev[0], dev[1], dev[0])
    log("Periodo reservado…")
    h = run_period(symbols, cache_dir, holdout[0], holdout[1], St.add_months(holdout[0], -1))
    v, crit = verdict(d, h)
    r = {"generado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "estrategia": R.STRATEGY,
         "version": R.VERSION, "veredicto": v, "criterios": crit, "pares": symbols,
         "periodos": {"desarrollo": dev, "reservado": holdout}, "desarrollo": d, "reservado": h,
         "costes_por_lado": {sc: {s: cost(s, sc) for s in symbols} for sc in SCENARIOS},
         "segundos": round(time.time() - t0)}
    (out_dir / "resultados_retest.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
    (out_dir / "informe_retest.md").write_text(report_md(r))
    log(f"Veredicto: {v}")
    return r


def _f(v, suf=""):
    return "N/D" if v is None else f"{v}{suf}"


def report_md(r):
    L = ["# EMA20 RETEST — CORE: backtest con velas reales de Binance", "",
         f"Generado {r['generado_utc']} · pares {', '.join(r['pares'])} · pre-registro "
         "`research/ema20_3m/PREREGISTRO_RETEST.md` · parámetros de la especificación sin cambios", "",
         f"## Veredicto: **{r['veredicto']}**", ""]
    for k, v in r["criterios"].items():
        L.append(f"- {'✅' if v else '❌'} {k.replace('_', ' ')}")
    L += ["", "| Periodo | Costes | Lado | Retorno | Operaciones | Acierto | FB | t | Caída máx. | Pares + | Riesgo mediano | R bruto medio |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for per, key in (("Desarrollo", "desarrollo"), ("Reservado", "reservado")):
        for scen in SCENARIOS:
            for side in ("todo", "solo_long", "solo_short"):
                x = r[key][f"{scen}_{side}"]
                L.append(f"| {per} | {scen} | {side.replace('_', ' ')} | {x['retorno_neto_pct']} % | {x['operaciones']} | "
                         f"{_f(x['acierto_pct'], ' %')} | {_f(x['factor_beneficio'])} | {_f(x['t_stat'])} | {x['max_dd_pct']} % | "
                         f"{x['pares_positivos']} | {_f(x.get('riesgo_mediano_pct'), ' %')} | {_f(x.get('r_bruto_medio'))} |")
    for per, key in (("desarrollo", "desarrollo"), ("reservado", "reservado")):
        L += ["", f"Contadores ({per}, costes base): " + json.dumps(r[key]["contadores"], ensure_ascii=False)]
    L += ["", "Retorno: cartera 1/5 por par, todo el capital del par en cada operación. Riesgo = distancia de la entrada al SL. "
          "R bruto medio = resultado antes de costes en unidades de riesgo (con 1:2, el punto de equilibrio bruto es 33,3 % de acierto). "
          "Cortos simulados como futuros sin financiación.", "",
          "Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales."]
    return "\n".join(L) + "\n"
