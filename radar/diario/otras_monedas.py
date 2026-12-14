"""Carry de financiación congelado (C_financiacion_0.01) en 12 monedas no usadas.

Pre-registro: research/diario/PREREGISTRO_OTRAS_MONEDAS.md. Solo backtest con datos públicos.
"""
from __future__ import annotations
import json
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from radar.diario import datos as X
from radar.diario import estudio as E
from radar.ema20 import data as D

SYMBOLS = ["BCHUSDT", "LTCUSDT", "EOSUSDT", "XLMUSDT", "TRXUSDT", "ADAUSDT",
           "XTZUSDT", "LINKUSDT", "XMRUSDT", "ETCUSDT", "ATOMUSDT", "DASHUSDT"]
VARIANT = {"familia": "C", "umbral": 0.0001}
PERIODS = [("2020-01", "2022-12"), ("2023-01", "2026-05"), ("2026-06", "2026-11"), ("2020-01", "2026-11")]
START, END = "2019-12", "2026-11"


def descargar(cache, log=print):
    jobs = [(k, s, m) for k in ("spot", "perp", "funding") for s in SYMBOLS for m in D.months(START, END)]
    miss = {}

    def one(j):
        k, s, m = j
        try:
            X.download_month(k, s, m, cache)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            miss[(k, s)] = miss.get((k, s), 0) + 1

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, jobs))
    for (k, s), n in sorted(miss.items()):
        log(f"  {k} {s}: faltan {n} meses")
    return {f"{k} {s}": n for (k, s), n in miss.items()}


def run(cache, out_dir, download=True, log=print):
    t0 = time.time()
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    faltan = descargar(cache, log) if download else {}
    data = E.Data(cache, START, END, SYMBOLS, True)
    cobertura = {}
    for s in SYMBOLS:
        both = sorted(d for d in data.spot[s] if d in data.perp[s])
        cobertura[s] = {"dias": len(both),
                        "desde": datetime.fromtimestamp(both[0] / 1000, timezone.utc).date().isoformat() if both else None,
                        "hasta": datetime.fromtimestamp(both[-1] / 1000, timezone.utc).date().isoformat() if both else None,
                        "cobros_financiacion": len(data.fund[s])}
    res = {"variante": "C_financiacion_0.01", "monedas": SYMBOLS, "faltan_meses": faltan, "cobertura": cobertura, "periodos": {}}
    for a, b in PERIODS:
        am, bm = E._ms(a, b)
        row = {}
        for scen in ("base", "estres"):
            ser, trs = E.run_variant(VARIANT, data, am, bm, scen)
            row[scen] = E.metrics(ser, trs)
        bh_spots = {s: {d: v for d, v in data.spot[s].items() if d in data.perp[s]} for s in SYMBOLS}
        row["comprar_y_mantener"] = E.buy_hold(bh_spots, am, bm)
        por = {}
        for s in SYMBOLS:
            one = E.Data.__new__(E.Data)
            one.spot, one.perp, one.fund = {s: data.spot[s]}, {s: data.perp[s]}, {s: data.fund[s]}
            ser, trs = E.run_variant(VARIANT, one, am, bm, "base")
            por[s] = E.metrics(ser, trs) if ser else {"dias": 0}
        row["por_moneda_base"] = por
        res["periodos"][f"{a}..{b}"] = row
    p = res["periodos"]
    crit = {
        "2020-22 positivo": p["2020-01..2022-12"]["base"]["retorno_neto_pct"] > 0,
        "2023-26/05 positivo": p["2023-01..2026-05"]["base"]["retorno_neto_pct"] > 0,
        "2026-06..11 no negativo": p["2026-06..2026-11"]["base"]["retorno_neto_pct"] >= 0,
        "todo con estres positivo": p["2020-01..2026-11"]["estres"]["retorno_neto_pct"] > 0,
        "t todo >= 2": (p["2020-01..2026-11"]["base"]["t"] or 0) >= 2,
    }
    res["criterios"] = crit
    res["veredicto"] = "RENTABLE" if all(crit.values()) else "NO RENTABLE"
    res["segundos"] = round(time.time() - t0)
    (out_dir / "resultados_otras_monedas.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    (out_dir / "informe_otras_monedas.md").write_text(report_md(res))
    log(f"veredicto {res['veredicto']}")
    return res


def _v(x, suf=" %"):
    return "N/D" if x is None else f"{x}{suf}"


def report_md(r):
    L = [f"# Carry de financiación en 12 monedas no usadas", "",
         f"Generado {datetime.now(timezone.utc).isoformat(timespec='seconds')} · pre-registro `research/diario/PREREGISTRO_OTRAS_MONEDAS.md`", "",
         f"## Veredicto: **{r['veredicto']}**", ""]
    L += [f"- {'✅' if ok else '❌'} {k}" for k, ok in r["criterios"].items()]
    L += ["", "## Cartera", "", "| Periodo | Costes | Retorno | Anual | Caída máx. | t | Operaciones | Acierto |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for per, row in r["periodos"].items():
        for scen in ("base", "estres", "comprar_y_mantener"):
            m = row[scen]
            L.append(f"| {per} | {scen.replace('_', ' ')} | {_v(m.get('retorno_neto_pct'))} | {_v(m.get('anual_pct'))} | {_v(m.get('max_dd_pct'))} | {_v(m.get('t'), '')} | {m.get('operaciones', '')} | {_v(m.get('acierto_pct')) if 'operaciones' in m else ''} |")
    L += ["", "## Cada moneda, costes base, 2020-01 a 2026-11", "", "| Moneda | Días con datos | Desde | Hasta | Retorno | Caída máx. | Operaciones |", "| --- | --- | --- | --- | --- | --- | --- |"]
    allp = r["periodos"]["2020-01..2026-11"]["por_moneda_base"]
    for s in r["monedas"]:
        c, m = r["cobertura"][s], allp[s]
        L.append(f"| {s} | {c['dias']} | {c['desde']} | {c['hasta']} | {_v(m.get('retorno_neto_pct'))} | {_v(m.get('max_dd_pct'))} | {m.get('operaciones', '')} |")
    if r["faltan_meses"]:
        L += ["", "Meses que no están en el archivo: " + ", ".join(f"{k} ({n})" for k, n in sorted(r["faltan_meses"].items()))]
    return "\n".join(L) + "\n"
