"""Radar intradía de baja latencia con velas cerradas y datos públicos de exchange.

No usa órdenes ni claves privadas. Escanea una cesta acotada cada minuto para
respetar límites de API; la señal exige consenso 1m/3m/5m y filtro 15m.
"""
from __future__ import annotations
import time
from . import data, storage, alerts
from .quant import features

INTERVALS = ("1m", "3m", "5m", "15m")
MAX_SYMBOLS = 8
MIN_SCORE = 78
POLL_SECONDS = 15


def _frame(symbol, interval):
    k = data.klines(symbol, interval, 120, closed=True)
    if not k or len(k.get("c", [])) < 55:
        return None
    f = features.compute(k)
    i = len(f.c) - 1
    return k, f, i


def _direction(f, i):
    c = f.c[i]
    e9, e20, e50 = (features.val(f.ema9, i), features.val(f.ema20, i),
                    features.val(f.ema50, i))
    rsi = features.val(f.rsi, i)
    macd = features.val(f.macd_hist, i)
    avg = features.val(f.vol_avg20_prev, i)
    relvol = f.v[i] / avg if avg else None
    if None in (e9, e20, e50, rsi, macd):
        return None
    loc = features.close_location(f, i)
    long_pts = (
        25 * (e9 > e20 > e50) +
        20 * (c > e9) +
        15 * (50 < rsi < 75) +
        15 * (macd > 0) +
        15 * (relvol is not None and relvol >= 1.15) +
        10 * (loc >= 0.65)
    )
    short_pts = (
        25 * (e9 < e20 < e50) +
        20 * (c < e9) +
        15 * (25 < rsi < 50) +
        15 * (macd < 0) +
        15 * (relvol is not None and relvol >= 1.15) +
        10 * (loc <= 0.35)
    )
    side = "LONG" if long_pts >= short_pts else "SHORT"
    return {"side": side, "score": round(max(long_pts, short_pts)),
            "price": c, "rsi": round(rsi, 1),
            "rel_volume": round(relvol, 2) if relvol is not None else None,
            "bar_time": int(f.t[i])}


def scan(settings=None):
    """Escanea la cesta de mayor interés; devuelve resumen y emite alertas nuevas."""
    settings = settings or {}
    rep = storage.read("latest.json", {}) or {}
    symbols = []
    for r in rep.get("ranking", [])[:5]:
        s = str(r.get("symbol", "")).upper()
        if s and s not in symbols:
            symbols.append(s)
    for s in ("BTC", "ETH"):
        if s not in symbols:
            symbols.append(s)
    for s in settings.get("watchlist", []):
        s = str(s).upper()
        if s and s not in symbols:
            symbols.append(s)
    symbols = symbols[:MAX_SYMBOLS]
    results, emitted, errors = [], 0, []
    for base in symbols:
        symbol = base + settings.get("quote", "USDT")
        frames = {}
        try:
            for interval in INTERVALS:
                frames[interval] = _frame(symbol, interval)
            if any(v is None for v in frames.values()):
                continue
            dirs = {tf: _direction(frames[tf][1], frames[tf][2]) for tf in INTERVALS}
            if any(v is None for v in dirs.values()):
                continue
            side = dirs["1m"]["side"]
            aligned = all(dirs[tf]["side"] == side for tf in ("3m", "5m", "15m"))
            score = round(sum(dirs[tf]["score"] for tf in ("1m", "3m", "5m")) / 3)
            if not aligned or score < MIN_SCORE:
                continue
            last = dirs["1m"]
            price = float(last["price"])
            atr = features.val(frames["1m"][1].atr, frames["1m"][2])
            if not atr or atr <= 0:
                continue
            risk = 1.5 * atr
            sign = 1 if side == "LONG" else -1
            entry_low, entry_high = ((price - 0.20 * atr, price + 0.05 * atr) if side == "LONG"
                                     else (price - 0.05 * atr, price + 0.20 * atr))
            entry = (entry_low + entry_high) / 2
            stop = entry - sign * risk
            plan = {"entry_low": entry_low, "entry_high": entry_high, "entry": entry, "stop": stop,
                    "invalidation": stop, "tp1": entry + sign * risk, "tp2": entry + sign * 2 * risk,
                    "tp3": entry + sign * 3 * risk, "risk_reward": "1R / 2R / 3R",
                    "management": "TP1: cerrar 33% y stop a entrada; TP2: cerrar 33%; TP3: resto",
                    "entry_rule": "Entrar solo si el precio sigue dentro de la zona; cancelar si se aleja >0.5 ATR."}
            signal = {"symbol": base, "side": side, "score": score, "price": price, **plan,
                      "timeframe": "1m", "consensus": {tf: dirs[tf]["side"] for tf in INTERVALS},
                      "rsi_1m": last["rsi"], "relative_volume_1m": last["rel_volume"],
                      "bar_time": last["bar_time"], "at": time.time(),
                      "source": data.source_used.get("klines", "exchange")}
            results.append(signal)
            kind = "INTRADAY LONG" if side == "LONG" else "INTRADAY SHORT"
            msg = (f"CRIPTO SPOT · {base}USDT · {side} · score técnico {score}/100 (no es probabilidad)\\n"
                   f"ENTRADA: {entry_low:.8g}–{entry_high:.8g} · referencia {entry:.8g}\\n"
                   f"STOP / INVALIDACIÓN: {stop:.8g}\\n"
                   f"TP1: {plan['tp1']:.8g} · TP2: {plan['tp2']:.8g} · TP3: {plan['tp3']:.8g}\\n"
                   f"Gestión: {plan['management']}\\n"
                   f"Confirmación: cierre 1m y consenso 1m/3m/5m/15m. Cancelar si sale de zona.\\n"
                   f"RSI 1m {last['rsi']} · volumen relativo {last['rel_volume']}x")
            created = alerts.emit(settings, kind, base, msg, extra=signal, dedupe_hours=0.5)
            emitted += int(created is not None)
        except Exception as exc:
            errors.append(f"{base}: {str(exc)[:120]}")
    state = {"at": time.time(), "symbols": symbols, "signals": results,
             "alerts_emitted": emitted, "errors": errors[:5], "intervals": list(INTERVALS)}
    storage.write("intraday.json", state)
    return state
