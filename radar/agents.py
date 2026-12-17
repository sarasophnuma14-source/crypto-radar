"""Pestaña "Agentes IA": cinco agentes de reglas votan sobre velas reales de oro (PAXG), BTC y otras cripto.

Los agentes son indicadores clásicos con una regla fija (no un modelo de IA ni una predicción). Solo análisis:
no hay operaciones, ganancias ni saldos simulados, y no es asesoría financiera.
"""
from __future__ import annotations
import threading
import time

from . import data, indicators as ix

SYMBOLS = {"PAXGUSDT": "Oro (PAXG)", "BTCUSDT": "Bitcoin", "ETHUSDT": "Ethereum", "SOLUSDT": "Solana", "XRPUSDT": "XRP"}
INTERVALS = {"5m": 300, "15m": 900, "1h": 3600}
TTL = 12
NOTE = ("Solo análisis; no es asesoría financiera. Cada agente aplica una regla fija a velas reales; "
        "el oro se muestra con PAXG, un token respaldado por oro físico, que sigue de cerca al XAU/USD.")
_cache, _lock = {}, threading.Lock()


def _vote(name, rule, v, detail):
    return {"agent": name, "rule": rule, "vote": v, "detail": detail}


def _agents(o, h, l, c, v):
    px = c[-1]
    out = []
    e20, e50 = ix.ema(c, 20)[-1], ix.ema(c, 50)[-1]
    if e20 is not None and e50 is not None:
        vt = "alcista" if px > e50 and e20 > e50 else "bajista" if px < e50 and e20 < e50 else "neutral"
        out.append(_vote("Tendencia", "EMA20 vs EMA50 y precio", vt, f"EMA20 {e20:,.2f} · EMA50 {e50:,.2f}"))
    r = ix.rsi(c, 14)[-1]
    if r is not None:
        vt = "alcista" if r >= 55 else "bajista" if r <= 45 else "neutral"
        out.append(_vote("Momentum", "RSI 14 (≥55 alcista, ≤45 bajista)", vt, f"RSI {r:.1f}"))
    _, _, hist = ix.macd(c)
    if hist[-1] is not None and hist[-2] is not None:
        vt = "alcista" if hist[-1] > 0 and hist[-1] >= hist[-2] else "bajista" if hist[-1] < 0 and hist[-1] <= hist[-2] else "neutral"
        out.append(_vote("MACD", "histograma y su dirección", vt, f"histograma {hist[-1]:+.4f}"))
    mid, up, lo, width = ix.bollinger(c, 20)
    a = ix.atr(h, l, c, 14)[-1]
    if mid[-1] and a:
        pos = (px - lo[-1]) / (up[-1] - lo[-1]) if up[-1] != lo[-1] else 0.5
        vt = "alcista" if 0.55 <= pos <= 0.95 else "bajista" if 0.05 <= pos <= 0.45 else "neutral"
        out.append(_vote("Volatilidad", "posición en bandas de Bollinger", vt, f"ATR {a / px * 100:.2f}% · banda {pos * 100:.0f}%"))
    hi, lw = max(h[-48:]), min(l[-48:])
    if hi > lw:
        pos = (px - lw) / (hi - lw)
        vt = "bajista" if pos >= 0.85 else "alcista" if pos <= 0.15 else "neutral"
        out.append(_vote("Zonas", "cerca de máximo o mínimo de 48 velas", vt,
                         f"mín {lw:,.2f} · máx {hi:,.2f} ({pos * 100:.0f}% del rango)"))
    return out


def snapshot(symbol="PAXGUSDT", interval="5m"):
    symbol = symbol.upper()
    if symbol not in SYMBOLS or interval not in INTERVALS:
        raise ValueError("símbolo o intervalo no válido")
    key = (symbol, interval)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    rows = data.kline_rows(symbol, interval, 120)

    o, h, l, c, v = ([float(r[i]) for r in rows] for i in (1, 2, 3, 4, 5))
    votes = _agents(o, h, l, c, v)
    n = {k: sum(x["vote"] == k for x in votes) for k in ("alcista", "bajista", "neutral")}
    lead = "alcista" if n["alcista"] > n["bajista"] and n["alcista"] >= 3 else \
           "bajista" if n["bajista"] > n["alcista"] and n["bajista"] >= 3 else "sin consenso"
    out = {"symbol": symbol, "name": SYMBOLS[symbol], "interval": interval, "price": c[-1],
           "change_pct": round((c[-1] / c[-24] - 1) * 100, 2) if len(c) > 24 else None,
           "candles": [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])] for r in rows[-60:]],
           "agents": votes, "counts": n, "consensus": lead, "total": len(votes),
           "source": data.source_used.get("klines"), "at": int(time.time() * 1000), "note": NOTE}
    with _lock:
        _cache[key] = (time.time(), out)
    return out
