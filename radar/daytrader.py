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
import time
import sys
import re
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

from . import storage, alerts
from .config import DATA_DIR, load_settings

NY = ZoneInfo("America/New_York")
VENDOR = Path(__file__).resolve().parent / "vendor_daytrader"
SCAN = VENDOR / "trader-scanner" / "scan.py"
TOOLS = {"news": "trader-news/news.py", "entry": "trader-entry/entry.py", "exit": "trader-exit/exit.py",
         "tm": "trader-timemachine/timemachine.py", "size": "trader-budget/size.py", "risk": "trader-risk/check.py",
         "facts": "trader-analyst/facts.py", "ptr": "trader-pelosi/ptr.py"}
# trader-broker (envío de órdenes) no está vendorizado: Crypto Radar nunca opera.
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


# ------------------------------------------------------------------ análisis de una señal (las skills encadenadas)
SYM_RE = re.compile(r"^[A-Z]{1,5}([.\-][A-Z])?$")
ANALYSIS_FILE = "daytrader_analysis.json"
_alock = threading.Lock()
analysis_status = {"running": None}


def _workdir():
    w = DATA_DIR / "daytrader"
    (w / "trader" / "state").mkdir(parents=True, exist_ok=True)
    ua = os.environ.get("SEC_USER_AGENT", "Crypto Radar contacto@example.com")
    cfg = {"budget": float(os.environ.get("DAYTRADER_BUDGET", "5000")), "cash_buffer_pct": 10, "max_position_pct": 75,
           "max_order_usd": 4000, "min_order_usd": 5, "max_loss_per_trade_usd": float(os.environ.get("DAYTRADER_MAX_LOSS", "50")),
           "max_daily_loss_usd": 150, "max_trades_per_day": 3, "max_orders_per_day": 10, "min_reward_risk": 1.0,
           "require_stop": True, "no_entries_before": "09:45", "no_entries_after": "15:30", "flat_by": "15:55",
           "fractional": False, "paper": True, "allow_options": False, "allow_margin": False, "allow_short": False,
           "sec_user_agent": ua}
    (w / "trader" / "config.json").write_text(json.dumps(cfg, indent=2))
    return w


def _tool(key, args, timeout=150):
    """Corre una skill vendorizada. Devuelve (código, texto). Los códigos 0 y 1 son normales (1 = 'no hay / no aplica')."""
    try:
        p = subprocess.run([sys.executable, str(VENDOR / TOOLS[key]), *args], cwd=str(_workdir()),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "Tiempo agotado."
    text = (p.stdout or "").strip()
    if p.returncode not in (0, 1):
        text = (text + "\n" + (p.stderr or "")).strip()
    return p.returncode, (text or (p.stderr or "").strip() or "(sin salida)")[:6000]


def analyze(symbol):
    """Encadena: noticias → entrada → stop/objetivo → simulación → tamaño → riesgo (+ resultados trimestrales).
    Solo informativo: nunca envía órdenes. Se detiene en 'entrada' si el setup todavía no se activó."""
    symbol = symbol.upper()
    if not SYM_RE.match(symbol):
        raise ValueError("símbolo no válido")
    if not _alock.acquire(blocking=False):
        return False
    analysis_status["running"] = symbol
    steps = []
    doc = {"symbol": symbol, "at": dt.datetime.now(dt.timezone.utc).isoformat(), "done": False, "steps": steps,
           "stopped": None}

    def save():
        allv = storage.read(ANALYSIS_FILE, {}) or {}
        allv[symbol] = doc
        storage.write(ANALYSIS_FILE, allv)

    def step(name, key, args):
        code, text = _tool(key, args)
        steps.append({"name": name, "code": code, "text": text})
        save()
        return code, text

    try:
        w = _workdir()
        for f in ("entry.json", "plan.json", "orders.json", "timemachine.json"):
            (w / "trader" / f).unlink(missing_ok=True)
        save()
        step("Noticias", "news", ["--tickers", symbol, "--hours", "24", "--dry-run"])
        code, _ = step("Entrada (¿ya se activó?)", "entry", ["check", symbol, "--setup", "orb", "--write"])
        if code != 0:
            doc["stopped"] = "El setup todavía no se activó (o ya venció): no hay plan que armar. Vuelve a analizar cuando dispare."
        else:
            step("Stop y objetivo", "exit", ["plan", "--stop", "or-mid", "--target", "1R", "--write"])
            if (w / "trader" / "plan.json").exists():
                step("Simulación de 10.000 sesiones", "tm", ["run", "--write", "--replays", os.environ.get("DAYTRADER_REPLAYS", "10000")])
                step("Tamaño de la posición", "size", ["--write"])
                if (w / "trader" / "orders.json").exists():
                    step("Chequeo de riesgo", "risk", ["--no-write"])
            else:
                doc["stopped"] = "No se pudo armar el plan (mira el paso anterior)."
        step("Resultados trimestrales", "facts", [symbol, "--no-filings"])
    except Exception as e:  # noqa: BLE001
        doc["stopped"] = "Error interno: " + str(e)[:200]
    finally:
        doc["done"] = True
        save()
        analysis_status["running"] = None
        _alock.release()
    return True


def analysis(symbol):
    symbol = symbol.upper()
    doc = (storage.read(ANALYSIS_FILE, {}) or {}).get(symbol)
    return dict(doc or {"symbol": symbol, "steps": [], "done": None}, running=analysis_status["running"])


_congress = {"at": 0, "text": ""}


def congress():
    """Últimas declaraciones de operaciones de Nancy Pelosi (House Clerk). Se guarda 30 min."""
    if time.time() - _congress["at"] > 1800 or not _congress["text"]:
        code, text = _tool("ptr", ["index", "--member", "pelosi", "--limit", "10"], timeout=120)
        _congress.update(at=time.time(), text=text)
    return {"text": _congress["text"], "at": _congress["at"]}
