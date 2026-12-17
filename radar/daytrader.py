"""Pestaña Day Trader: escáner en vivo de rupturas del rango de apertura (ORB) en acciones de EE. UU.

Solo informativo: no se conecta a ningún broker ni envía órdenes. No es asesoría financiera.
Corre el escáner vendorizado (radar/vendor_daytrader/scan.py) como proceso aparte, solo en horario de mercado,
sobre una lista corta de acciones líquidas (el plan gratis de Render no aguanta escanear ~5.900 símbolos).
"""
from __future__ import annotations
import datetime as dt
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

from . import storage, alerts
from .config import DATA_DIR, load_settings

NY = ZoneInfo("America/New_York")
SCAN = Path(__file__).resolve().parent / "vendor_daytrader" / "scan.py"
EVERY_S = int(os.environ.get("DAYTRADER_EVERY_MIN", "5")) * 60
START, END = dt.time(9, 45), dt.time(15, 30)
DISCLAIMER = "Solo información; no es asesoría financiera ni una orden. Datos de Yahoo con retraso."
DEFAULT_SYMBOLS = ("AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA,AMD,NFLX,AVGO,ORCL,CRM,ADBE,INTC,QCOM,MU,SMCI,PLTR,COIN,MSTR,"
                   "HOOD,SOFI,UBER,SHOP,SQ,PYPL,BA,DIS,NKE,SBUX,JPM,BAC,GS,WFC,XOM,CVX,F,GM,RIVN,NIO,"
                   "SPY,QQQ,IWM,SOXL,TQQQ,ARKK,GLD,SLV,MARA,RIOT")
FILE = "daytrader.json"
status = {"scanning": False, "last_run": None, "last_error": None}
_lock = threading.Lock()


def symbols():
    raw = os.environ.get("DAYTRADER_SYMBOLS") or load_settings().get("daytrader_symbols") or DEFAULT_SYMBOLS
    out = []
    for s in str(raw).replace(" ", "").upper().split(","):
        if s and len(s) <= 6 and s.replace(".", "").replace("-", "").isalpha() and s not in out:
            out.append(s)
    return out[:150]


def market_open(now=None):
    now = now or dt.datetime.now(NY)
    return now.weekday() < 5 and START <= now.time() <= END


def state():
    st = storage.read(FILE, {}) or {}
    st.setdefault("date", None)
    st.setdefault("signals", [])
    return dict(st, status=dict(status), market_open=market_open(), every_min=EVERY_S // 60,
                symbols=len(symbols()), disclaimer=DISCLAIMER)


def _run_scanner(syms):
    work = DATA_DIR / "daytrader"
    work.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([sys.executable, str(SCAN), "orb", "--json", "--quiet", "--no-write",
                        "--symbols", ",".join(syms)], cwd=str(work), capture_output=True, text=True, timeout=240)
    # el escáner sale con código 1 cuando simplemente no hay señales
    if p.returncode not in (0, 1):
        raise RuntimeError((p.stderr or p.stdout or "falló el escáner").strip()[-300:])
    out = p.stdout
    return json.loads(out[out.index("{"):])


def _message(h):
    n = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "N/D"
    return (f"{h['symbol']}: cerró sobre el techo de su rango de apertura ({n(h.get('or_low'))}–{n(h.get('or_high'))}) "
            f"a {n(h.get('price'))}, {h.get('pct_over', 'N/D')}% por encima (vela {h.get('at', 'N/D')} ET). {DISCLAIMER}")


def run_once(force=False):
    """Un escaneo. Devuelve cuántas señales nuevas encontró. Sin mercado abierto no hace nada (salvo force)."""
    if not force and not market_open():
        return 0
    if not _lock.acquire(blocking=False):
        return 0
    status["scanning"] = True
    try:
        today = dt.datetime.now(NY).date().isoformat()
        st = storage.read(FILE, {}) or {}
        if st.get("date") != today:
            st = {"date": today, "signals": []}
        seen = {s["symbol"] for s in st["signals"]}
        doc = _run_scanner(symbols())
        new = [h for h in doc.get("hits", []) if h.get("symbol") not in seen]
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        for h in new:
            st["signals"].append({"symbol": h["symbol"], "price": h.get("price"), "or_low": h.get("or_low"),
                                  "or_high": h.get("or_high"), "pct_over": h.get("pct_over"),
                                  "bar": h.get("at"), "detected_at": stamp})
        st["last_run"], st["scanned"] = stamp, (doc.get("counts") or {}).get("scanned")
        storage.write(FILE, st)
        for h in new:
            try:
                alerts.telegram(load_settings(), "DAY TRADER · señal ORB\n" + _message(h))
            except Exception:
                pass
        status["last_run"], status["last_error"] = stamp, None
        return len(new)
    except Exception as e:  # noqa: BLE001
        status["last_error"] = str(e)[:300]
        return 0
    finally:
        status["scanning"] = False
        _lock.release()
