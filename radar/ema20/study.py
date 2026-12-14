"""Estudio pre-registrado de la estrategia EMA 20 en 3 minutos (research/ema20_3m/PREREGISTRO.md).

Fases:
  1. desarrollo (2023-01 a 2026-05): las 48 variantes en los 5 pares, walk-forward 6/3 meses y selección final;
  2. congelación: la variante elegida se escribe en seleccion_congelada.json ANTES de cargar un solo dato del holdout;
  3. holdout (2026-06 a 2026-11): solo la variante congelada (más la base, como referencia), una vez.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import calendar
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from radar.ema20 import data as D
from radar.ema20 import strategy as S

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
DEV = ("2023-01", "2026-05")
HOLDOUT = ("2026-06", "2026-11")
TRAIN_M, TEST_M = 6, 3
MIN_TRADES_TRAIN = 100


def month_ms(m):
    y, mo = map(int, m.split("-"))
    return calendar.timegm((y, mo, 1, 0, 0, 0)) * 1000


def add_months(m, k):
    y, mo = map(int, m.split("-")); mo += k
    y += (mo - 1) // 12; mo = (mo - 1) % 12 + 1
    return f"{y:04d}-{mo:02d}"


def wf_windows(dev=DEV, train_m=TRAIN_M, test_m=TEST_M):
    """[(train_a, train_b, test_a, test_b, etiqueta)] en ms, intervalos [a, b)."""
    end = month_ms(add_months(dev[1], 1))
    out, ta = [], dev[0]
    while True:
        te_a = add_months(ta, train_m)
        if month_ms(te_a) >= end:
            break
        te_b = min(month_ms(add_months(te_a, test_m)), end)
        out.append((month_ms(ta), month_ms(te_a), month_ms(te_a), te_b, te_a))
        ta = add_months(ta, test_m)
    return out


def window_ret(trades_by_sym, a, b):
    """Cartera 1/N sin rebalanceo: retorno de las operaciones que ENTRAN en [a, b). Devuelve (retorno, operaciones)."""
    rs, n = [], 0
    for trs in trades_by_sym.values():
        eq = 1.0
        for tr in trs:
            if a <= tr["t_in"] < b:
                eq *= 1 + tr["net"]; n += 1
        rs.append(eq - 1)
    return (sum(rs) / len(rs) if rs else 0.0), n


def portfolio_curve(trades_by_sym):
    """Curva de la cartera (cierres de operaciones) y su caída máxima."""
    eqs = {s: 1.0 for s in trades_by_sym}
    ev = sorted((tr["t_out"], s, tr["net"]) for s, trs in trades_by_sym.items() for tr in trs)
    peak, mdd, port = 1.0, 0.0, 1.0
    for _, s, r in ev:
        eqs[s] *= 1 + r
        port = sum(eqs.values()) / len(eqs)
        peak = max(peak, port); mdd = max(mdd, 1 - port / peak)
    return port - 1, mdd


def port_summary(trades_by_sym):
    allt = sorted((tr for trs in trades_by_sym.values() for tr in trs), key=lambda x: x["t_out"])
    s = S.summarize(allt)
    ret, mdd = portfolio_curve(trades_by_sym)
    s["retorno_neto_pct"] = round(ret * 100, 2)          # cartera 1/N (no el encadenado de todas las operaciones)
    s["max_dd_pct"] = round(mdd * 100, 2)
    s["por_par_pct"] = {sym: S.summarize(trs)["retorno_neto_pct"] for sym, trs in trades_by_sym.items()}
    s["pares_positivos"] = sum(1 for v in s["por_par_pct"].values() if v > 0)
    return s


def buy_hold(bars, start_k):
    out = {}
    for s, b in bars.items():
        if len(b["c"]) > start_k.get(s, 0) + 1:
            out[s] = round((b["c"][-1] / b["o"][start_k.get(s, 0)] - 1) * 100, 2)
    return out


def run(cache_dir, out_dir, symbols=SYMBOLS, download=True, log=print, dev=DEV, holdout=HOLDOUT,
        train_m=TRAIN_M, test_m=TEST_M, min_trades=MIN_TRADES_TRAIN, family="v1"):
    t0 = time.time()
    cache_dir, out_dir = Path(cache_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if download:
        log("Descargando velas de 3 minutos (solo la primera vez tarda)…")
        D.download(symbols, dev[0], holdout[1], cache_dir, log)

    # ---------------------------------------------------------------- 1. desarrollo
    cfgs = S.configs(family)
    log(f"Fase 1: desarrollo ({dev[0]} a {dev[1]}), familia {family}, {len(cfgs)} variantes…")
    bars, feats = {}, {}
    for s in symbols:
        b = D.load(s, dev[0], dev[1], cache_dir)
        if len(b["c"]) < S.WARMUP + 1000:
            raise RuntimeError(f"{s}: faltan velas en el periodo de desarrollo ({len(b['c'])})")
        bars[s], feats[s] = b, S.features(b)
    data_info = {s: {"velas": len(b["c"]), "huecos": b["gaps"]} for s, b in bars.items()}
    res = {}                       # id -> {sym: trades}
    for i, p in enumerate(cfgs):
        cid = S.cfg_id(p)
        res[cid] = {s: S.stamp(S.simulate(bars[s], feats[s], p, S.cost_per_side(s))["trades"], bars[s]) for s in symbols}
        if (i + 1) % 8 == 0:
            log(f"  {i + 1}/{len(cfgs)} variantes")

    wins = wf_windows(dev, train_m, test_m)
    wf_rows, chain = [], 1.0
    per_cfg_test = {cid: [] for cid in res}
    for tra, trb, tea, teb, label in wins:
        best, best_lr = None, 0.0
        for cid, tb in res.items():
            r, n = window_ret(tb, tra, trb)
            per_cfg_test[cid].append(window_ret(tb, tea, teb)[0])
            if n >= min_trades and r > -1 and math.log1p(r) > best_lr:
                best, best_lr = cid, math.log1p(r)
        if best:
            r, n = window_ret(res[best], tea, teb)
        else:
            r, n = 0.0, 0
        chain *= 1 + r
        wf_rows.append({"prueba_desde": label, "variante": best or "SIN OPERAR",
                        "retorno_entrenamiento_pct": round((math.expm1(best_lr)) * 100, 2) if best else None,
                        "retorno_prueba_pct": round(r * 100, 2), "operaciones_prueba": n})
    wf = {"ventanas": wf_rows, "retorno_encadenado_pct": round((chain - 1) * 100, 2),
          "ventanas_positivas": sum(1 for w in wf_rows if w["retorno_prueba_pct"] > 0),
          "ventanas_sin_operar": sum(1 for w in wf_rows if w["variante"] == "SIN OPERAR")}

    dev_rank = []
    for cid, tb in res.items():
        ps = port_summary(tb)
        pos_w = sum(1 for x in per_cfg_test[cid] if x > 0)
        dev_rank.append({"variante": cid, **{k: ps[k] for k in ("retorno_neto_pct", "operaciones", "acierto_pct",
                                                                    "factor_beneficio", "max_dd_pct", "pares_positivos")},
                         "ventanas_prueba_positivas": pos_w, "ventanas": len(wins)})
    dev_rank.sort(key=lambda r: r["retorno_neto_pct"], reverse=True)
    eligible = [r for r in dev_rank if r["ventanas_prueba_positivas"] * 2 >= r["ventanas"]]
    frozen = (eligible or dev_rank)[0]
    frozen_cfg = next(p for p in cfgs if S.cfg_id(p) == frozen["variante"])
    base_id = S.cfg_id(S.BASE)
    base_dev = next((r for r in dev_rank if r["variante"] == base_id), None)
    if base_dev is None:           # familia v2: la base no está entre sus variantes; se corre aparte como referencia
        tb = {s: S.stamp(S.simulate(bars[s], feats[s], S.BASE, S.cost_per_side(s))["trades"], bars[s]) for s in symbols}
        ps = port_summary(tb)
        base_dev = {"variante": base_id, **{k: ps[k] for k in ("retorno_neto_pct", "operaciones", "acierto_pct",
                                                                 "factor_beneficio", "max_dd_pct", "pares_positivos")}}

    # ---------------------------------------------------------------- 2. congelación (antes de tocar el holdout)
    sel = {"congelada_en_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "variante": frozen["variante"], "parametros": frozen_cfg, "cumple_consistencia": bool(eligible),
           "desarrollo": frozen}
    (out_dir / "seleccion_congelada.json").write_text(json.dumps(sel, indent=1, ensure_ascii=False))
    log(f"Variante congelada: {frozen['variante']}")

    # ---------------------------------------------------------------- 3. holdout
    log(f"Fase 3: holdout ({holdout[0]} a {holdout[1]}), una sola pasada…")
    warm = add_months(holdout[0], -1)
    hb, hf, hk = {}, {}, {}
    for s in symbols:
        b = D.load(s, warm, holdout[1], cache_dir)
        k0 = next((i for i, t in enumerate(b["t"]) if t >= month_ms(holdout[0])), None)
        if k0 is None or len(b["c"]) - k0 < 1000:
            raise RuntimeError(f"{s}: faltan velas en el holdout")
        hb[s], hf[s], hk[s] = b, S.features(b), k0
    hold = {}
    for name, p in (("congelada", frozen_cfg), ("base", S.BASE)):
        for scen in ("base", "bnb", "estres"):
            tb, mdd_sym = {}, {}
            for s in symbols:
                r = S.simulate(hb[s], hf[s], p, S.cost_per_side(s, scen), start=hk[s])
                tb[s] = S.stamp(r["trades"], hb[s]); mdd_sym[s] = round(r["mdd"] * 100, 2)
            ps = port_summary(tb); ps["max_dd_por_par_pct"] = mdd_sym
            hold[f"{name}_{scen}"] = ps
    devscen = {}
    for scen in ("bnb", "estres"):
        tb = {s: S.stamp(S.simulate(bars[s], feats[s], frozen_cfg, S.cost_per_side(s, scen))["trades"], bars[s])
              for s in symbols}
        devscen[scen] = port_summary(tb)

    h, hs = hold["congelada_base"], hold["congelada_estres"]
    checks = {
        "walk_forward_positivo": wf["retorno_encadenado_pct"] > 0,
        "holdout_positivo": h["retorno_neto_pct"] > 0,
        "factor_beneficio_holdout_>=_1.10": (h["factor_beneficio"] or 0) >= 1.10,
        "t_stat_holdout_>=_2": (h["t_stat"] or 0) >= 2,
        "aguanta_costes_de_estres": hs["retorno_neto_pct"] > 0 or hs["retorno_neto_pct"] >= -0.5 * h["retorno_neto_pct"],
        "positiva_en_>=_3_pares": h["pares_positivos"] >= 3,
        "consistente_en_walk_forward": bool(eligible),
    }
    verdict = "RENTABLE" if all(checks.values()) else "NO RENTABLE"
    out = {"generado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "familia": family,
           "veredicto": verdict,
           "periodos": {"desarrollo": list(dev), "holdout": list(holdout)},
           "criterios": checks, "datos": data_info, "pares": symbols,
           "costes_por_lado": {s: S.cost_per_side(s) for s in symbols},
           "walk_forward": wf, "seleccion": sel, "desarrollo_top10": dev_rank[:10],
           "desarrollo_base": base_dev,
           "desarrollo_congelada_escenarios": devscen, "holdout": hold,
           "comprar_y_mantener_pct": {"desarrollo": buy_hold(bars, {s: S.WARMUP for s in symbols}),
                                      "holdout": buy_hold(hb, hk)},
           "segundos": round(time.time() - t0)}
    (out_dir / "resultados.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    (out_dir / "informe.md").write_text(report_md(out))
    log(f"Veredicto: {verdict}. Informe: {out_dir / 'informe.md'}")
    return out


def _f(v, suf=""):
    return "N/D" if v is None else f"{v}{suf}"


def report_md(r):
    v2 = r.get("familia") == "v2"
    L = [f"# Estrategia EMA 20 en 3 minutos: resultados" + (" (familia v2, mejoras)" if v2 else ""), "",
         f"Generado {r['generado_utc']} · pares {', '.join(r['pares'])} · pre-registro "
         f"`research/ema20_3m/{'PREREGISTRO_V2.md' if v2 else 'PREREGISTRO.md'}`", "",
         f"## Veredicto: **{r['veredicto']}**", ""]
    for k, v in r["criterios"].items():
        L.append(f"- {'✅' if v else '❌'} {k.replace('_', ' ')}")
    b = r["desarrollo_base"]
    L += ["", "## La estrategia tal cual (cruce del cierre con la EMA 20, sin filtros)", "",
          f"Desarrollo {r['periodos']['desarrollo'][0]} a {r['periodos']['desarrollo'][1]}: retorno {b['retorno_neto_pct']} %, {b['operaciones']} operaciones, "
          f"acierto {_f(b['acierto_pct'], ' %')}, factor de beneficio {_f(b['factor_beneficio'])}, caída máxima {b['max_dd_pct']} %.",
          ""]
    hb = r["holdout"]["base_base"]
    L += [f"Holdout {r['periodos']['holdout'][0]} a {r['periodos']['holdout'][1]}: retorno {hb['retorno_neto_pct']} %, {hb['operaciones']} operaciones, "
          f"acierto {_f(hb['acierto_pct'], ' %')}, factor de beneficio {_f(hb['factor_beneficio'])}.", "",
          "## Walk-forward (6 meses de entrenamiento, 3 de prueba)", "",
          f"Encadenado: **{r['walk_forward']['retorno_encadenado_pct']} %** · ventanas positivas "
          f"{r['walk_forward']['ventanas_positivas']} de {len(r['walk_forward']['ventanas'])} · sin operar "
          f"{r['walk_forward']['ventanas_sin_operar']}", "",
          "| Prueba desde | Variante elegida | Entrenamiento | Prueba | Operaciones |", "| --- | --- | --- | --- | --- |"]
    for w in r["walk_forward"]["ventanas"]:
        L.append(f"| {w['prueba_desde']} | {w['variante']} | {_f(w['retorno_entrenamiento_pct'], ' %')} | "
                 f"{w['retorno_prueba_pct']} % | {w['operaciones_prueba']} |")
    s = r["seleccion"]
    L += ["", f"## Variante congelada: `{s['variante']}`", "",
          f"Cumple la condición de consistencia: {'sí' if s['cumple_consistencia'] else 'no'}.", "",
          "| Periodo | Costes | Retorno | Operaciones | Acierto | Factor de beneficio | t | Caída máx. | Pares positivos |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    d = s["desarrollo"]
    L.append(f"| Desarrollo | base | {d['retorno_neto_pct']} % | {d['operaciones']} | {_f(d['acierto_pct'], ' %')} | "
             f"{_f(d['factor_beneficio'])} | | {d['max_dd_pct']} % | {d['pares_positivos']} |")
    for scen in ("bnb", "estres"):
        x = r["desarrollo_congelada_escenarios"][scen]
        L.append(f"| Desarrollo | {scen} | {x['retorno_neto_pct']} % | {x['operaciones']} | {_f(x['acierto_pct'], ' %')} | "
                 f"{_f(x['factor_beneficio'])} | {_f(x['t_stat'])} | {x['max_dd_pct']} % | {x['pares_positivos']} |")
    for scen in ("base", "bnb", "estres"):
        x = r["holdout"][f"congelada_{scen}"]
        L.append(f"| Holdout | {scen} | {x['retorno_neto_pct']} % | {x['operaciones']} | {_f(x['acierto_pct'], ' %')} | "
                 f"{_f(x['factor_beneficio'])} | {_f(x['t_stat'])} | {x['max_dd_pct']} % | {x['pares_positivos']} |")
    L += ["", "## Las 10 mejores variantes en desarrollo", "",
          "| Variante | Retorno | Operaciones | Acierto | FB | Caída máx. | Ventanas + |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["desarrollo_top10"]:
        L.append(f"| {x['variante']} | {x['retorno_neto_pct']} % | {x['operaciones']} | {_f(x['acierto_pct'], ' %')} | "
                 f"{_f(x['factor_beneficio'])} | {x['max_dd_pct']} % | {x['ventanas_prueba_positivas']}/{x['ventanas']} |")
    bh = r["comprar_y_mantener_pct"]
    L += ["", "## Comparación: comprar y mantener", "",
          f"Desarrollo: {bh['desarrollo']}", "", f"Holdout: {bh['holdout']}", "",
          "Costes por lado (comisión + deslizamiento): " + ", ".join(f"{k} {v * 100:.3f} %" for k, v in r["costes_por_lado"].items()),
          "", "Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales."]
    return "\n".join(L) + "\n"
