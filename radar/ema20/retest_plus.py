"""EMA20 RETEST PLUS: intento pre-registrado de hacer rentable el patrón de EMA20 RETEST (research/ema20_3m/PREREGISTRO_RETEST_PLUS.md).

Fuera de la versión CORE: temporalidades mayores (agregadas desde las velas de 3 minutos), stop más amplio, objetivo 3R,
filtro de tendencia con la EMA 200 y solo largos. Búsqueda solo en 2023-01 a 2026-05 con walk-forward; la variante
elegida se congela antes de cargar cualquier dato de los dos periodos fuera de muestra. Solo investigación, sin órdenes.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import itertools
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from radar.ema20 import data as D, retest as R, strategy as S, study as St

TFS = {"15m": 15, "1h": 60, "4h": 240}
SIDES = ("ambos", "long")
TRENDS = ("ninguna", "ema200")
SL_BUFS = (0.25, 1.0)
RRS = (2.0, 3.0)
MIN_BARS = 200
MIN_RISK_X_ROUNDTRIP = 3.0
MIN_TRADES_TRAIN = 30
N_VARIANTS = len(TFS) * len(SIDES) * len(TRENDS) * len(SL_BUFS) * len(RRS)
T_BONFERRONI = 3.08          # z de una cola para p = 0,05 / 48
DEV = St.DEV
HOLDOUT = St.HOLDOUT
PRE = ("2020-01", "2022-12")
SCEN = ("base", "bnb", "estres", "futuros")


def configs():
    return [{"tf": tf, "lados": sd, "tendencia": tr, "sl_buf": sb, "rr": rr}
            for tf, sd, tr, sb, rr in itertools.product(TFS, SIDES, TRENDS, SL_BUFS, RRS)]


def cfg_id(p):
    return f"{p['tf']}|{p['lados']}|{p['tendencia']}|sl{p['sl_buf']}|{p['rr']:.0f}R"


def cost(sym, scen):
    if scen == "futuros":
        return 0.0005 + S.SLIP.get(sym, S.SLIP_DEFAULT)
    return S.cost_per_side(sym, scen)


def min_risk(sym):
    return MIN_RISK_X_ROUNDTRIP * 2 * S.cost_per_side(sym, "base")


def resample(b, minutes):
    """Agrega velas de 3 minutos en velas de `minutes`, alineadas a UTC. Una vela agregada puede venir incompleta junto
    a un hueco del archivo; el motor detecta el hueco entre velas agregadas."""
    ms = minutes * 60_000
    t, o, h, l, c = [], [], [], [], []
    for ti, oi, hi, li, ci in zip(b["t"], b["o"], b["h"], b["l"], b["c"]):
        g = ti - ti % ms
        if t and t[-1] == g:
            h[-1] = max(h[-1], hi); l[-1] = min(l[-1], li); c[-1] = ci
        else:
            t.append(g); o.append(oi); h.append(hi); l.append(li); c.append(ci)
    return {"sym": b["sym"], "t": t, "o": o, "h": h, "l": l, "c": c, "v": [0.0] * len(t), "bar_ms": ms}


class EnginePlus(R.Engine):
    def __init__(self, symbol, p):
        super().__init__(symbol, timeframe=p["tf"], bar_ms=TFS[p["tf"]] * 60_000, sl_buf_atr=p["sl_buf"], rr=p["rr"],
                         min_bars=MIN_BARS)
        self.p = p
        self.e200 = None

    def _update_indicators(self, o, h, l, c):
        super()._update_indicators(o, h, l, c)
        k = 2.0 / 201
        self.e200 = c if self.e200 is None else c * k + self.e200 * (1 - k)

    def _reset(self):
        super()._reset()
        self.e200 = None

    def accept(self, direction, close):
        if self.p["lados"] == "long" and direction != "LONG":
            return False
        if self.p["tendencia"] == "ema200":
            return close > self.e200 if direction == "LONG" else close < self.e200
        return True


def run_cfg(tf_bars, p, scen, a_ms=None, b_ms=None):
    out = {}
    for s, b in tf_bars[p["tf"]].items():
        out[s], _ = R.backtest(b, cost(s, scen), a_ms, b_ms, engine=EnginePlus(s, p), min_risk=min_risk(s))
    return out


def load_tf(symbols, cache, a, b):
    raw = {s: D.load(s, a, b, cache) for s in symbols}
    return {tf: {s: resample(raw[s], m) for s in symbols} for tf, m in TFS.items()}


def pooled_t(trade_lists):
    r = [t["net"] for tl in trade_lists for trs in tl.values() for t in trs]
    n = len(r)
    if n < 2:
        return None
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
    return round(m / (sd / math.sqrt(n)), 2) if sd > 0 else None


def summ(tb):
    s = St.port_summary(tb)
    s["solo_long_pct"] = St.port_summary({k: [t for t in v if t["dir"] == "LONG"] for k, v in tb.items()})["retorno_neto_pct"]
    return s


def run(cache_dir, out_dir, symbols=St.SYMBOLS, download=True, log=print):
    t0 = time.time()
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    cfgs = configs()
    assert len(cfgs) == N_VARIANTS == 48

    # ------------------------------------------------------------ 1. búsqueda, solo desarrollo
    if download:
        D.download(symbols, DEV[0], DEV[1], cache_dir, log)
    log(f"Fase 1: {len(cfgs)} variantes en {DEV[0]} a {DEV[1]}…")
    dev_bars = load_tf(symbols, cache_dir, *DEV)
    res = {}
    for i, p in enumerate(cfgs):
        res[cfg_id(p)] = run_cfg(dev_bars, p, "base")
        if (i + 1) % 12 == 0:
            log(f"  {i + 1}/{len(cfgs)}")
    wins = St.wf_windows(DEV)
    per_test = {cid: [] for cid in res}
    wf_rows, chain = [], 1.0
    for tra, trb, tea, teb, label in wins:
        best, best_lr = None, 0.0
        for cid, tb in res.items():
            r, n = St.window_ret(tb, tra, trb)
            per_test[cid].append(St.window_ret(tb, tea, teb)[0])
            if n >= MIN_TRADES_TRAIN and r > -1 and math.log1p(r) > best_lr:
                best, best_lr = cid, math.log1p(r)
        r, n = St.window_ret(res[best], tea, teb) if best else (0.0, 0)
        chain *= 1 + r
        wf_rows.append({"prueba_desde": label, "variante": best or "SIN OPERAR",
                        "retorno_entrenamiento_pct": round(math.expm1(best_lr) * 100, 2) if best else None,
                        "retorno_prueba_pct": round(r * 100, 2), "operaciones_prueba": n})
    wf = {"ventanas": wf_rows, "retorno_encadenado_pct": round((chain - 1) * 100, 2),
          "ventanas_positivas": sum(1 for w in wf_rows if w["retorno_prueba_pct"] > 0),
          "ventanas_sin_operar": sum(1 for w in wf_rows if w["variante"] == "SIN OPERAR")}
    rank = []
    for cid, tb in res.items():
        ps = St.port_summary(tb)
        rank.append({"variante": cid, **{k: ps[k] for k in ("retorno_neto_pct", "operaciones", "acierto_pct",
                                                              "factor_beneficio", "t_stat", "max_dd_pct", "pares_positivos")},
                     "ventanas_prueba_positivas": sum(1 for x in per_test[cid] if x > 0), "ventanas": len(wins)})
    rank.sort(key=lambda r: r["retorno_neto_pct"], reverse=True)
    eligible = [r for r in rank if r["ventanas_prueba_positivas"] * 2 >= r["ventanas"]]
    frozen = (eligible or rank)[0]
    fcfg = next(p for p in cfgs if cfg_id(p) == frozen["variante"])

    # ------------------------------------------------------------ 2. congelación
    sel = {"congelada_en_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variante": frozen["variante"],
           "parametros": fcfg, "cumple_consistencia": bool(eligible), "desarrollo": frozen}
    (out_dir / "seleccion_congelada_retest_plus.json").write_text(json.dumps(sel, indent=1, ensure_ascii=False))
    log(f"Variante congelada: {frozen['variante']}")

    # ------------------------------------------------------------ 3. fuera de muestra, una vez
    if download:
        D.download(symbols, St.add_months(HOLDOUT[0], -2), HOLDOUT[1], cache_dir, log)
        D.download(symbols, PRE[0], PRE[1], cache_dir, log)
    oos = {}
    for name, (a, b, warm) in {"reservado_2026": (HOLDOUT[0], HOLDOUT[1], St.add_months(HOLDOUT[0], -2)),
                               "previo_2020_2022": (PRE[0], PRE[1], PRE[0])}.items():
        log(f"Fuera de muestra: {name}…")
        bars = load_tf(symbols, cache_dir, warm, b)
        a_ms, b_ms = St.month_ms(a), St.month_ms(St.add_months(b, 1))
        oos[name] = {"_trades": run_cfg(bars, fcfg, "base", a_ms, b_ms)}
        oos[name]["base"] = summ(oos[name]["_trades"])
        for scen in SCEN[1:]:
            oos[name][scen] = summ(run_cfg(bars, fcfg, scen, a_ms, b_ms))
        oos[name]["comprar_y_mantener_pct"] = {
            s: round((bb["c"][-1] / bb["o"][next((i for i, t in enumerate(bb["t"]) if t >= a_ms), 0)] - 1) * 100, 2)
            for s, bb in bars["4h"].items()}
    h, pr = oos["reservado_2026"], oos["previo_2020_2022"]
    hb, hs = h["base"]["retorno_neto_pct"], h["estres"]["retorno_neto_pct"]
    t_oos = pooled_t([h["_trades"], pr["_trades"]])
    crit = {"walk_forward_positivo": wf["retorno_encadenado_pct"] > 0,
            "consistente_en_walk_forward": bool(eligible),
            f"t_desarrollo_>=_{T_BONFERRONI}_(Bonferroni_48)": (frozen["t_stat"] or -99) >= T_BONFERRONI,
            "reservado_2026_positivo": hb > 0,
            "reservado_2026_factor_>=_1.10": (h["base"]["factor_beneficio"] or 0) >= 1.10,
            "reservado_2026_>=_3_pares": h["base"]["pares_positivos"] >= 3,
            "reservado_2026_aguanta_estres": hb > 0 and (hs > 0 or abs(hs) <= hb / 2),
            "previo_2020_2022_positivo": pr["base"]["retorno_neto_pct"] > 0,
            "previo_2020_2022_factor_>=_1.10": (pr["base"]["factor_beneficio"] or 0) >= 1.10,
            "t_fuera_de_muestra_>=_2": (t_oos or -99) >= 2}
    verdict = "RENTABLE" if all(crit.values()) else "NO RENTABLE"
    for v in oos.values():
        v.pop("_trades")
    out = {"generado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "veredicto": verdict,
           "criterios": crit, "t_fuera_de_muestra": t_oos, "seleccion": sel, "walk_forward": wf,
           "desarrollo_ranking": rank, "fuera_de_muestra": oos, "pares": symbols,
           "segundos": round(time.time() - t0)}
    (out_dir / "resultados_retest_plus.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    (out_dir / "informe_retest_plus.md").write_text(report_md(out))
    log(f"Veredicto: {verdict}")
    return out


def _f(v, suf=""):
    return "N/D" if v is None else f"{v}{suf}"


def report_md(r):
    s = r["seleccion"]
    L = ["# EMA20 RETEST PLUS: intento de hacerla rentable", "",
         f"Generado {r['generado_utc']} · pre-registro `research/ema20_3m/PREREGISTRO_RETEST_PLUS.md` · 48 variantes", "",
         f"## Veredicto: **{r['veredicto']}**", ""]
    for k, v in r["criterios"].items():
        L.append(f"- {'✅' if v else '❌'} {k.replace('_', ' ')}")
    wf = r["walk_forward"]
    L += ["", f"## Variante congelada: `{s['variante']}`", "",
          "| Periodo | Costes | Retorno | Operaciones | Acierto | FB | t | Caída máx. | Pares + | Solo LONG |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    d = s["desarrollo"]
    L.append(f"| Desarrollo 2023-01 a 2026-05 | base | {d['retorno_neto_pct']} % | {d['operaciones']} | {_f(d['acierto_pct'], ' %')} | "
             f"{_f(d['factor_beneficio'])} | {_f(d['t_stat'])} | {d['max_dd_pct']} % | {d['pares_positivos']} | |")
    for name, lab in (("reservado_2026", "Reservado 2026-06 a 2026-11"), ("previo_2020_2022", "Previo 2020-01 a 2022-12")):
        for scen in SCEN:
            x = r["fuera_de_muestra"][name][scen]
            L.append(f"| {lab} | {scen} | {x['retorno_neto_pct']} % | {x['operaciones']} | {_f(x['acierto_pct'], ' %')} | "
                     f"{_f(x['factor_beneficio'])} | {_f(x['t_stat'])} | {x['max_dd_pct']} % | {x['pares_positivos']} | {x['solo_long_pct']} % |")
    L += ["", f"t de los dos periodos fuera de muestra juntos: {_f(r['t_fuera_de_muestra'])}", ""]
    for name in ("reservado_2026", "previo_2020_2022"):
        L.append(f"Comprar y mantener ({name}): {r['fuera_de_muestra'][name]['comprar_y_mantener_pct']}  ")
    L += ["", "## Walk-forward (6 meses de entrenamiento, 3 de prueba)", "",
          f"Encadenado: **{wf['retorno_encadenado_pct']} %** · ventanas positivas {wf['ventanas_positivas']} de "
          f"{len(wf['ventanas'])} · sin operar {wf['ventanas_sin_operar']}", "",
          "| Prueba desde | Variante elegida | Entrenamiento | Prueba | Operaciones |", "| --- | --- | --- | --- | --- |"]
    for w in wf["ventanas"]:
        L.append(f"| {w['prueba_desde']} | {w['variante']} | {_f(w['retorno_entrenamiento_pct'], ' %')} | "
                 f"{w['retorno_prueba_pct']} % | {w['operaciones_prueba']} |")
    L += ["", "## Las 10 mejores variantes en desarrollo", "",
          "| Variante | Retorno | Operaciones | Acierto | FB | t | Caída máx. | Ventanas + |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["desarrollo_ranking"][:10]:
        L.append(f"| {x['variante']} | {x['retorno_neto_pct']} % | {x['operaciones']} | {_f(x['acierto_pct'], ' %')} | "
                 f"{_f(x['factor_beneficio'])} | {_f(x['t_stat'])} | {x['max_dd_pct']} % | {x['ventanas_prueba_positivas']}/{x['ventanas']} |")
    L += ["", "Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales."]
    return "\n".join(L) + "\n"
