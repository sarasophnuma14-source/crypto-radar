"""Estudio pre-registrado de estrategias diarias sin EMA (research/diario/PREREGISTRO.md).

Familias: A ruptura de Donchian, B momentum de serie temporal (ambas solo compras en spot) y C cobro de financiación
(spot comprado y perpetuo vendido). Señal al cierre, ejecución en la apertura siguiente. Solo investigación: no opera.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from radar.diario import datos as X
from radar.ema20 import study as St

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
DEV = ("2023-01", "2026-05")
OOS_LIMPIO = ("2018-01", "2019-12")
OOS_LIMPIO_C = ("2020-01", "2022-12")
OOS_2026 = ("2026-06", "2026-11")
WARMUP_MONTHS = 8
DAY = 86_400_000
SLIP = {"BTCUSDT": 0.0002, "ETHUSDT": 0.0002}
T_BONF = 2.69                 # z de una cola para p = 0,05 / 14
VOL_TARGET = 0.40


def variants():
    out = []
    for n, m in ((20, 10), (55, 20), (100, 50)):
        for va in (False, True):
            out.append({"familia": "A", "N": n, "M": m, "vol": va})
    for lb in (30, 90, 180):
        for va in (False, True):
            out.append({"familia": "B", "L": lb, "vol": va})
    for thr in (0.0, 0.0001):
        out.append({"familia": "C", "umbral": thr})
    return out


def vid(p):
    if p["familia"] == "A":
        return f"A_donchian_{p['N']}_{p['M']}" + ("_vol" if p["vol"] else "")
    if p["familia"] == "B":
        return f"B_momentum_{p['L']}" + ("_vol" if p["vol"] else "")
    return f"C_financiacion_{p['umbral'] * 100:.2f}"


def costs(sym, scen="base"):
    slip = SLIP.get(sym, 0.0004) * (2 if scen == "estres" else 1)
    mult = 2 if scen == "estres" else 1
    return 0.0010 * mult + slip, 0.0005 * mult + slip          # spot, perpetuo


# ------------------------------------------------------------------ señales (peso objetivo decidido al cierre k)
def _vol_scale(c, k):
    if k < 31:
        return 0.0
    r = [math.log(c[i] / c[i - 1]) for i in range(k - 29, k + 1)]
    m = sum(r) / 30
    v = math.sqrt(sum((x - m) ** 2 for x in r) / 29) * math.sqrt(365)
    return min(1.0, VOL_TARGET / v) if v > 0 else 0.0


def weights_directional(p, t, h, l, c):
    w, inpos = [0.0] * len(c), False
    for k in range(len(c)):
        if p["familia"] == "A":
            n, m = p["N"], p["M"]
            if k >= n:
                if not inpos and c[k] > max(h[k - n:k]):
                    inpos = True
                elif inpos and c[k] < min(l[k - m:k]):
                    inpos = False
        else:
            lb = p["L"]
            weekday = (t[k] // DAY + 3) % 7          # 0 = lunes (el 1970-01-01 fue jueves)
            if k >= lb and weekday == 0:
                inpos = c[k] / c[k - lb] - 1 > 0
        w[k] = (1.0 if not p["vol"] else _vol_scale(c, k)) if inpos else 0.0
    return w


def weights_carry(p, t, fund):
    """fund: lista (t, tasa). Media de las tasas con hora en los 3 días que terminan al cierre del día k."""
    w, inpos, j, win = [0.0] * len(t), False, 0, []
    for k in range(len(t)):
        close_t = t[k] + DAY
        while j < len(fund) and fund[j][0] < close_t:
            win.append(fund[j]); j += 1
        win = [f for f in win if f[0] >= close_t - 3 * DAY]
        if len(win) >= 6:
            avg = sum(f[1] for f in win) / len(win)
            if not inpos and avg > p["umbral"]:
                inpos = True
            elif inpos and avg < 0:
                inpos = False
        else:
            inpos = False
        w[k] = 1.0 if inpos else 0.0
    return w


# ------------------------------------------------------------------ simulación de un par
def sim_pair(p, sym, spot, perp, fund, scen="base"):
    """Retornos diarios del par (fecha = apertura del día en que se cobra), operaciones cerradas y exposición."""
    cs, cf = costs(sym, scen)
    days = sorted(spot)
    if p["familia"] == "C":
        days = [d for d in days if d in perp]
    if len(days) < 3:
        return {}, []
    t = days
    o = [spot[d][0] for d in t]; h = [spot[d][1] for d in t]; l = [spot[d][2] for d in t]; c = [spot[d][3] for d in t]
    if p["familia"] == "C":
        w = weights_carry(p, t, fund)
        po = [perp[d][0] for d in t]
        fi, fsum = 0, []
        for k in range(len(t)):                         # financiación cobrada mientras se mantiene de la apertura k a la k+1
            a, b = t[k] + 60_000, t[k] + DAY + 60_000
            s = 0.0
            while fi < len(fund) and fund[fi][0] < a:
                fi += 1
            jj = fi
            while jj < len(fund) and fund[jj][0] < b:
                s += fund[jj][1]; jj += 1
            fsum.append(s)
    else:
        w = weights_directional(p, t, h, l, c)
    rets, trades, cur, prev = {}, [], None, 0.0
    for k in range(len(t) - 2):
        if t[k + 2] - t[k + 1] != DAY:                   # hueco en los datos: ese día no se cuenta
            continue
        wk = w[k]
        if p["familia"] == "C":
            spot_r = o[k + 2] / o[k + 1] - 1
            perp_r = po[k + 2] / po[k + 1] - 1
            r = 0.5 * wk * (spot_r - perp_r + fsum[k + 1]) - 0.5 * abs(wk - prev) * (cs + cf)
        else:
            r = wk * (o[k + 2] / o[k + 1] - 1) - abs(wk - prev) * cs
        rets[t[k + 1]] = r
        if wk > 0 and prev == 0:
            cur = {"t_in": t[k + 1], "eq": 1.0}
        if cur is not None:
            cur["eq"] *= 1 + r
        if wk == 0 and prev > 0 and cur is not None:
            trades.append({"t_in": cur["t_in"], "t_out": t[k + 1], "net": cur["eq"] - 1}); cur = None
        prev = wk
    return rets, trades


def portfolio(pair_rets, a_ms, b_ms):
    days = sorted({d for r in pair_rets.values() for d in r if a_ms <= d < b_ms})
    out = []
    for d in days:
        xs = [r[d] for r in pair_rets.values() if d in r]
        out.append((d, sum(xs) / len(xs)))
    return out


def metrics(series, trades=None):
    n = len(series)
    if n < 2:
        return {"dias": n, "retorno_neto_pct": 0.0, "t": None}
    r = [x for _, x in series]
    eq, peak, mdd = 1.0, 1.0, 0.0
    for x in r:
        eq *= 1 + x; peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
    out = {"dias": n, "retorno_neto_pct": round((eq - 1) * 100, 2),
           "anual_pct": round((eq ** (365 / n) - 1) * 100, 2) if eq > 0 else -100.0,
           "max_dd_pct": round(mdd * 100, 2), "t": round(m / sd * math.sqrt(n), 2) if sd > 0 else None,
           "sharpe_anual": round(m / sd * math.sqrt(365), 2) if sd > 0 else None}
    if trades is not None:
        out["operaciones"] = len(trades)
        out["acierto_pct"] = round(sum(1 for x in trades if x["net"] > 0) / len(trades) * 100, 1) if trades else None
    return out


def buy_hold(spots, a_ms, b_ms):
    pr = {}
    for s, sp in spots.items():
        d = sorted(sp)
        pr[s] = {d[i + 1]: sp[d[i + 2]][0] / sp[d[i + 1]][0] - 1 for i in range(len(d) - 2) if d[i + 2] - d[i + 1] == DAY}
    return metrics(portfolio(pr, a_ms, b_ms))


class Data:
    def __init__(self, cache, a, b, symbols, need_perp):
        self.spot = {s: X.load("spot", s, a, b, cache) for s in symbols}
        self.perp = {s: X.load("perp", s, a, b, cache) for s in symbols} if need_perp else {}
        self.fund = {s: X.load("funding", s, a, b, cache) for s in symbols} if need_perp else {}


def run_variant(p, data, a_ms, b_ms, scen="base"):
    pr, trs = {}, []
    for s, sp in data.spot.items():
        if not sp:
            continue
        r, tr = sim_pair(p, s, sp, data.perp.get(s, {}), data.fund.get(s, []), scen)
        if r:
            pr[s] = r
        trs += [x for x in tr if a_ms <= x["t_in"] < b_ms]
    return portfolio(pr, a_ms, b_ms), trs


def _ms(a, b):
    return St.month_ms(a), St.month_ms(St.add_months(b, 1))


def run(cache, out_dir, symbols=SYMBOLS, download=True, log=print):
    t0 = time.time()
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    vs = variants()
    assert len(vs) == 14
    warm = St.add_months(DEV[0], -WARMUP_MONTHS)
    if download:
        X.download(("spot", "perp", "funding"), symbols, warm, DEV[1], cache, log)
    log("Fase 1: 14 variantes en el desarrollo…")
    data = Data(cache, warm, DEV[1], symbols, True)
    a_ms, b_ms = _ms(*DEV)
    series = {vid(p): run_variant(p, data, a_ms, b_ms) for p in vs}
    wins = St.wf_windows(DEV)
    wf_rows, chain = [], 1.0
    pos_windows = {k: 0 for k in series}
    for tra, trb, tea, teb, label in wins:
        best, best_t = None, None
        for k, (ser, _) in series.items():
            tr = metrics([x for x in ser if tra <= x[0] < trb])
            te = metrics([x for x in ser if tea <= x[0] < teb])
            if te["retorno_neto_pct"] > 0:
                pos_windows[k] += 1
            if tr["retorno_neto_pct"] > 0 and tr["t"] is not None and (best_t is None or tr["t"] > best_t):
                best, best_t = k, tr["t"]
        r = metrics([x for x in series[best][0] if tea <= x[0] < teb])["retorno_neto_pct"] if best else 0.0
        chain *= 1 + r / 100
        wf_rows.append({"prueba_desde": label, "variante": best or "EFECTIVO", "t_entrenamiento": best_t,
                        "retorno_prueba_pct": r})
    wf = {"ventanas": wf_rows, "retorno_encadenado_pct": round((chain - 1) * 100, 2),
          "ventanas_positivas": sum(1 for w in wf_rows if w["retorno_prueba_pct"] > 0)}
    rank = []
    for k, (ser, trs) in series.items():
        rank.append({"variante": k, **metrics(ser, trs), "ventanas_prueba_positivas": pos_windows[k], "ventanas": len(wins)})
    rank.sort(key=lambda x: x["t"] if x["t"] is not None else -99, reverse=True)
    eligible = [x for x in rank if x["ventanas_prueba_positivas"] * 2 >= x["ventanas"]]
    frozen = (eligible or rank)[0]
    fp = next(p for p in vs if vid(p) == frozen["variante"])
    sel = {"congelada_en_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variante": frozen["variante"],
           "parametros": fp, "cumple_consistencia": bool(eligible), "desarrollo": frozen}
    (out_dir / "seleccion_congelada.json").write_text(json.dumps(sel, indent=1, ensure_ascii=False))
    log(f"Variante congelada: {frozen['variante']}")

    # ---------------------------------------------------------------- fuera de muestra, una vez
    clean = OOS_LIMPIO_C if fp["familia"] == "C" else OOS_LIMPIO
    oos, pooled = {}, []
    for name, (a, b) in (("limpio", clean), ("2026", OOS_2026)):
        w0 = St.add_months(a, -WARMUP_MONTHS) if name == "2026" else St.add_months(a, -WARMUP_MONTHS)
        if download:
            X.download(("spot", "perp", "funding") if fp["familia"] == "C" else ("spot",), symbols, w0, b, cache, log)
        d = Data(cache, w0, b, symbols, fp["familia"] == "C")
        am, bm = _ms(a, b)
        ser, trs = run_variant(fp, d, am, bm)
        ser_s, trs_s = run_variant(fp, d, am, bm, "estres")
        pooled += ser
        oos[name] = {"periodo": [a, b], "base": metrics(ser, trs), "estres": metrics(ser_s, trs_s),
                     "comprar_y_mantener": buy_hold(d.spot, am, bm),
                     "pares": sorted(s for s, sp in d.spot.items() if any(am <= x < bm for x in sp))}
    t_pool = metrics(pooled)["t"]
    crit = {"walk_forward_positivo": wf["retorno_encadenado_pct"] > 0,
            "consistente_en_walk_forward": bool(eligible),
            f"t_desarrollo_>=_{T_BONF}_(Bonferroni_14)": (frozen["t"] or -99) >= T_BONF,
            "limpio_positivo": oos["limpio"]["base"]["retorno_neto_pct"] > 0,
            "2026_positivo": oos["2026"]["base"]["retorno_neto_pct"] > 0,
            "2026_positivo_con_estres": oos["2026"]["estres"]["retorno_neto_pct"] > 0,
            "t_fuera_de_muestra_>=_2": (t_pool or -99) >= 2}
    verdict = "RENTABLE" if all(crit.values()) else "NO RENTABLE"
    out = {"generado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "veredicto": verdict,
           "criterios": crit, "t_fuera_de_muestra": t_pool, "seleccion": sel, "walk_forward": wf,
           "desarrollo_ranking": rank, "desarrollo_comprar_y_mantener": buy_hold(data.spot, a_ms, b_ms),
           "fuera_de_muestra": oos, "segundos": round(time.time() - t0)}
    (out_dir / "resultados.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    (out_dir / "informe.md").write_text(report_md(out))
    log(f"Veredicto: {verdict}")
    return out


def _f(v, suf=""):
    return "N/D" if v is None else f"{v}{suf}"


def report_md(r):
    s = r["seleccion"]
    L = ["# Estrategias diarias sin EMA: resultados", "",
         f"Generado {r['generado_utc']} · pre-registro `research/diario/PREREGISTRO.md` · 14 variantes", "",
         f"## Veredicto: **{r['veredicto']}**", ""]
    for k, v in r["criterios"].items():
        L.append(f"- {'✅' if v else '❌'} {k.replace('_', ' ')}")
    L += ["", f"## Variante congelada: `{s['variante']}`", "",
          "| Periodo | Costes | Retorno | Anual | Caída máx. | Sharpe | t | Operaciones | Acierto |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    d = s["desarrollo"]
    bh = r["desarrollo_comprar_y_mantener"]
    L.append(f"| Desarrollo 2023-01 a 2026-05 | base | {d['retorno_neto_pct']} % | {d['anual_pct']} % | {d['max_dd_pct']} % | "
             f"{_f(d['sharpe_anual'])} | {_f(d['t'])} | {d.get('operaciones')} | {_f(d.get('acierto_pct'), ' %')} |")
    L.append(f"| Desarrollo | comprar y mantener | {bh['retorno_neto_pct']} % | {bh['anual_pct']} % | {bh['max_dd_pct']} % | "
             f"{_f(bh['sharpe_anual'])} | {_f(bh['t'])} | | |")
    for name in ("limpio", "2026"):
        o = r["fuera_de_muestra"][name]
        lab = f"{o['periodo'][0]} a {o['periodo'][1]}"
        for scen in ("base", "estres"):
            x = o[scen]
            L.append(f"| {lab} | {scen} | {x['retorno_neto_pct']} % | {x.get('anual_pct')} % | {x.get('max_dd_pct')} % | "
                     f"{_f(x.get('sharpe_anual'))} | {_f(x.get('t'))} | {x.get('operaciones')} | {_f(x.get('acierto_pct'), ' %')} |")
        b = o["comprar_y_mantener"]
        L.append(f"| {lab} | comprar y mantener | {b['retorno_neto_pct']} % | {b.get('anual_pct')} % | {b.get('max_dd_pct')} % | "
                 f"{_f(b.get('sharpe_anual'))} | {_f(b.get('t'))} | | |")
    L += ["", f"t de los dos periodos fuera de muestra juntos: {_f(r['t_fuera_de_muestra'])}", "",
          "## Walk-forward (6 meses de entrenamiento, 3 de prueba)", "",
          f"Encadenado: **{r['walk_forward']['retorno_encadenado_pct']} %** · ventanas positivas "
          f"{r['walk_forward']['ventanas_positivas']} de {len(r['walk_forward']['ventanas'])}", "",
          "| Prueba desde | Variante elegida | t entrenamiento | Prueba |", "| --- | --- | --- | --- |"]
    for w in r["walk_forward"]["ventanas"]:
        L.append(f"| {w['prueba_desde']} | {w['variante']} | {_f(w['t_entrenamiento'])} | {w['retorno_prueba_pct']} % |")
    L += ["", "## Las 14 variantes en desarrollo", "",
          "| Variante | Retorno | Caída máx. | Sharpe | t | Operaciones | Acierto | Ventanas + |",
          "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["desarrollo_ranking"]:
        L.append(f"| {x['variante']} | {x['retorno_neto_pct']} % | {x['max_dd_pct']} % | {_f(x['sharpe_anual'])} | {_f(x['t'])} | "
                 f"{x.get('operaciones')} | {_f(x.get('acierto_pct'), ' %')} | {x['ventanas_prueba_positivas']}/{x['ventanas']} |")
    L += ["", "Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales."]
    return "\n".join(L) + "\n"
