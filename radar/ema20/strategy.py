"""Estrategia EMA 20 en velas de 3 minutos: indicadores, variantes y simulador de un par (solo compras, spot).

Reglas de ejecución (sin mirar el futuro):
  - la señal se decide con la vela k cerrada y la orden se llena en la apertura de k+1;
  - stop y objetivo se revisan dentro de cada vela, también la de entrada; si la vela toca los dos, cuenta el stop;
  - si la vela abre más allá del stop (hueco), se ejecuta a la apertura;
  - costes por lado = comisión + deslizamiento, aplicados al precio de entrada y de salida.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import itertools
import math

ENTRIES = ("cruce", "retroceso")
TRENDS = ("ninguno", "ema200", "1h")
EXITS = ("cruce", "atr_1_2", "atr_1.5_3", "trailing")
MIN_ATR = (0.0, 0.0025)
BASE = {"entrada": "cruce", "tendencia": "ninguno", "salida": "cruce", "atr_min": 0.0}
WARMUP = 1200            # velas antes de operar (la EMA 400 necesita asentarse)
ATR_MAX_BARS = 60        # 3 horas como máximo en las salidas por ATR

FEE = {"base": 0.0010, "bnb": 0.00075, "estres": 0.0020}
SLIP = {"BTCUSDT": 0.0002, "ETHUSDT": 0.0002}
SLIP_DEFAULT = 0.0004


def cost_per_side(sym, scen="base"):
    slip = SLIP.get(sym, SLIP_DEFAULT)
    return FEE[scen] + (slip * 2 if scen == "estres" else slip)


def configs():
    out = []
    for e, t, x, a in itertools.product(ENTRIES, TRENDS, EXITS, MIN_ATR):
        out.append({"entrada": e, "tendencia": t, "salida": x, "atr_min": a})
    return out


def cfg_id(p):
    return f"{p['entrada']}|{p['tendencia']}|{p['salida']}|atr{p['atr_min'] * 100:.2f}"


# ------------------------------------------------------------------ indicadores
def ema(x, n):
    a = 2.0 / (n + 1); out = [0.0] * len(x)
    if not x:
        return out
    e = x[0]
    for i, v in enumerate(x):
        e = e + a * (v - e); out[i] = e
    return out


def atr(h, l, c, n=14):
    out = [0.0] * len(c)
    if not c:
        return out
    a = h[0] - l[0]
    for i in range(len(c)):
        tr = h[i] - l[i] if i == 0 else max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        a = tr if i == 0 else a + (tr - a) / n
        out[i] = a
    return out


def features(b):
    """Series que usan todas las variantes. Cada valor en k solo usa velas hasta k."""
    o, h, l, c = b["o"], b["h"], b["l"], b["c"]
    n = len(c)
    e20, e50, e200, e400 = ema(c, 20), ema(c, 50), ema(c, 200), ema(c, 400)
    a = atr(h, l, c)
    F = {"e20": e20, "atr": a}
    F["ent_cruce"] = [False] + [c[k] > e20[k] and c[k - 1] <= e20[k - 1] for k in range(1, n)]
    F["ent_retroceso"] = [False] * 5 + [
        e20[k] > e50[k] and e20[k] > e20[k - 5] and l[k] <= e20[k] + 0.25 * a[k] and c[k] > e20[k] and c[k] > o[k]
        for k in range(5, n)]
    F["tr_ninguno"] = [True] * n
    F["tr_ema200"] = [c[k] > e200[k] for k in range(n)]
    F["tr_1h"] = [False] * 20 + [c[k] > e400[k] and e400[k] > e400[k - 20] for k in range(20, n)]
    F["vol_ok"] = [c[k] > 0 and a[k] / c[k] >= 0.0025 for k in range(n)]
    F["ex_cruce"] = [c[k] < e20[k] for k in range(n)]
    F["ex_trailing"] = [c[k] < e20[k] - 0.5 * a[k] for k in range(n)]
    return F


# ------------------------------------------------------------------ simulador
def simulate(b, F, p, cost, start=WARMUP):
    """Opera un par con la variante p. Devuelve operaciones y métricas de la curva marcada a mercado."""
    o, h, l, c, t = b["o"], b["h"], b["l"], b["c"], b["t"]
    n = len(c)
    ENT = F["ent_" + p["entrada"]]; TR = F["tr_" + p["tendencia"]]
    VOL = F["vol_ok"] if p["atr_min"] > 0 else None
    A = F["atr"]
    x = p["salida"]
    EXS = F["ex_cruce"] if x == "cruce" else F["ex_trailing"] if x == "trailing" else None
    stop_k, tgt_k = {"cruce": (None, None), "trailing": (1.5, None), "atr_1_2": (1.0, 2.0),
                     "atr_1.5_3": (1.5, 3.0)}[x]
    max_bars = ATR_MAX_BARS if x.startswith("atr") else None

    trades = []
    eq, peak, mdd, in_bars = 1.0, 1.0, 0.0, 0
    pos = None          # dict: k0, px (precio bruto), eff (con costes), stop, tgt, eq0
    pend = None
    for k in range(max(start, 1), n):
        if pend == "buy":
            px = o[k]; eff = px * (1 + cost)
            ak = A[k - 1]
            pos = {"k0": k, "px": px, "eff": eff, "eq0": eq,
                   "stop": px - stop_k * ak if stop_k else None, "tgt": px + tgt_k * ak if tgt_k else None}
        elif pend == "sell":
            eq = _close(trades, pos, t[k], o[k], cost, k, "señal")
            pos = None
        pend = None
        if pos is not None:
            out_px = None; why = None
            st, tg = pos["stop"], pos["tgt"]
            if st is not None and l[k] <= st:
                out_px, why = (o[k] if o[k] <= st else st), "stop"
            elif tg is not None and h[k] >= tg:
                out_px, why = (o[k] if o[k] >= tg else tg), "objetivo"
            if out_px is not None:
                eq = _close(trades, pos, t[k], out_px, cost, k, why)
                pos = None
            else:
                in_bars += 1
                val = pos["eq0"] * c[k] * (1 - cost) / pos["eff"]
                peak = max(peak, val); mdd = max(mdd, 1 - val / peak)
                held = k - pos["k0"] + 1
                if (EXS is not None and EXS[k]) or (max_bars and held >= max_bars):
                    pend = "sell"
        if pos is None and pend is None and k + 1 < n:
            if ENT[k] and TR[k] and (VOL is None or VOL[k]):
                pend = "buy"
        peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
    if pos is not None:                       # cierre forzado al final de los datos
        eq = _close(trades, pos, t[n - 1], c[n - 1], cost, n - 1, "fin")
        peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
    return {"trades": trades, "eq": eq, "mdd": mdd, "exposure": in_bars / max(1, n - start)}


def _close(trades, pos, t_exit, px, cost, k, why):
    net = px * (1 - cost) / pos["eff"] - 1
    trades.append({"t_in": None, "k_in": pos["k0"], "t_out": t_exit, "net": net, "gross": px / pos["px"] - 1,
                   "bars": k - pos["k0"] + 1, "why": why})
    return pos["eq0"] * (1 + net)


def stamp(trades, b):
    for tr in trades:
        tr["t_in"] = b["t"][tr["k_in"]]
    return trades


def summarize(trades):
    """Métricas de una lista de operaciones (todo el capital en cada una)."""
    n = len(trades)
    if not n:
        return {"operaciones": 0, "retorno_neto_pct": 0.0, "acierto_pct": None, "factor_beneficio": None,
                "media_op_pct": None, "t_stat": None, "max_dd_pct": 0.0}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for tr in trades:
        eq *= 1 + tr["net"]; peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
    r = [tr["net"] for tr in trades]
    wins = [x for x in r if x > 0]; loss = [x for x in r if x <= 0]
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) if n > 1 else 0.0
    return {"operaciones": n, "retorno_neto_pct": round((eq - 1) * 100, 2),
            "acierto_pct": round(len(wins) / n * 100, 1),
            "factor_beneficio": round(sum(wins) / -sum(loss), 3) if loss and sum(loss) < 0 else None,
            "media_op_pct": round(m * 100, 4), "t_stat": round(m / (sd / math.sqrt(n)), 2) if sd > 0 else None,
            "max_dd_pct": round(mdd * 100, 2)}
