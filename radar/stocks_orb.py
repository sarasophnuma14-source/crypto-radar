"""Opening Range Breakout para acciones USA.

Yahoo chart se considera fuente retrasada/no apta para ejecución. El motor solo
emite setups si el proveedor devuelve datos recientes (<= MAX_DATA_AGE_SECONDS).
No envía órdenes ni utiliza credenciales privadas.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from . import alerts, storage

ET = ZoneInfo("America/New_York")
SYMBOLS = ("SPY", "QQQ", "IWM", "SLV", "GLD", "AAPL", "NVDA", "TSLA", "UBER", "WFC", "XOM")
POLL_SECONDS = 300
MAX_DATA_AGE_SECONDS = 120
OPENING_RANGE_MINUTES = 30
MIN_RELATIVE_VOLUME = 1.20


def _chart(symbol: str) -> dict:
    params = urllib.parse.urlencode({"range": "5d", "interval": "5m", "includePrePost": "false"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 CryptoRadar/2.1"})
    with urllib.request.urlopen(req, timeout=12) as response:
        payload = json.loads(response.read())
    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result:
        err = payload.get("chart", {}).get("error")
        raise RuntimeError(str(err or "Yahoo sin datos"))
    q = result["indicators"]["quote"][0]
    rows = []
    now_ts = time.time()
    for i, ts in enumerate(result.get("timestamp") or []):
        if ts + 300 > now_ts:  # solo velas 5m cerradas
            continue
        vals = [q.get(k, [None] * len(result["timestamp"]))[i] for k in ("open", "high", "low", "close", "volume")]
        if any(v is None for v in vals):
            continue
        stamp = dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(ET)
        if stamp.weekday() < 5 and (stamp.hour > 9 or (stamp.hour == 9 and stamp.minute >= 30)) and stamp.hour < 16:
            rows.append({"ts": ts, "time": stamp, "o": float(vals[0]), "h": float(vals[1]),
                         "l": float(vals[2]), "c": float(vals[3]), "v": float(vals[4] or 0)})
    return {"rows": rows, "meta": result.get("meta", {})}


def _setup(symbol: str, now: dt.datetime | None = None) -> dict | None:
    now = now or dt.datetime.now(ET)
    if now.weekday() >= 5 or now.time() < dt.time(10, 0) or now.time() >= dt.time(16, 0):
        return None
    data = _chart(symbol)
    rows = [r for r in data["rows"] if r["time"].date() == now.date()]
    opening = [r for r in rows if dt.time(9, 30) <= r["time"].time() < dt.time(10, 0)]
    later = [r for r in rows if r["time"].time() >= dt.time(10, 0)]
    if len(opening) < 4 or not later:
        return None
    last = later[-1]
    age = time.time() - (last["ts"] + 300)
    if age > MAX_DATA_AGE_SECONDS:
        return {"symbol": symbol, "status": "STALE_DATA", "data_age_seconds": round(age),
                "source": "Yahoo Finance chart", "delayed": True}
    high = max(r["h"] for r in opening)
    low = min(r["l"] for r in opening)
    width = high - low
    if width <= 0:
        return None
    avg_vol = sum(r["v"] for r in rows[-21:-1]) / max(1, len(rows[-21:-1]))
    relvol = last["v"] / avg_vol if avg_vol else 0
    side = "LONG" if last["c"] > high else "SHORT" if last["c"] < low else None
    if not side or relvol < MIN_RELATIVE_VOLUME:
        return None
    entry = last["c"]
    stop = low if side == "LONG" else high
    risk = abs(entry - stop)
    if risk <= 0 or risk / entry > 0.04:
        return None
    sign = 1 if side == "LONG" else -1
    return {"symbol": symbol, "side": side, "entry": entry, "stop": stop,
            "tp1": entry + sign * risk, "tp2": entry + sign * 2 * risk,
            "tp3": entry + sign * 3 * risk, "orb_high": high, "orb_low": low,
            "relative_volume": round(relvol, 2), "data_age_seconds": round(age),
            "bar_time": last["ts"], "source": "Yahoo Finance chart", "delayed": False,
            "status": "SETUP_CANDIDATE"}


def scan(settings=None) -> dict:
    results, errors = [], []
    for symbol in SYMBOLS:
        try:
            item = _setup(symbol)
            if item:
                results.append(item)
                if item["status"] == "SETUP_CANDIDATE":
                    kind = "STOCK ORB LONG" if item["side"] == "LONG" else "STOCK ORB SHORT"
                    msg = (f"ACCIONES USA · ORB {item['side']} · {symbol}\n"
                           f"Entrada de referencia: {item['entry']:.4f}\n"
                           f"Stop: {item['stop']:.4f}\n"
                           f"TP1: {item['tp1']:.4f} · TP2: {item['tp2']:.4f} · TP3: {item['tp3']:.4f}\n"
                           f"Rango 9:30–10:00 ET: {item['orb_low']:.4f}–{item['orb_high']:.4f}\n"
                           f"Volumen relativo: {item['relative_volume']}x · dato {item['data_age_seconds']}s\n"
                           "Solo candidato: verifica cotización en tiempo real y spread antes de operar.")
                    alerts.emit(settings or {}, kind, symbol, msg, extra=item, dedupe_hours=1)
        except Exception as exc:
            errors.append(f"{symbol}: {str(exc)[:100]}")
    state = {"at": time.time(), "source": "Yahoo Finance chart", "signals": results,
             "errors": errors[:5], "symbols": list(SYMBOLS),
             "execution_ready": False,
             "note": "Yahoo puede entregar datos retrasados; no usar estos niveles como órdenes ejecutables."}
    storage.write("stocks_orb.json", state)
    return state
