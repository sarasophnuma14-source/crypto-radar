"""EMA20 RETEST — CORE: motor de señales por velas de 3 minutos, réplica de la especificación de la usuaria.

Parámetros fijos (no se optimizan): EMA 20 (semilla SMA), ATR 14 Wilder (semilla SMA de los 14 primeros TR),
3 velas previas opuestas, espera máxima 10 velas, penetración máxima 0,5 ATR, pendiente de 5 velas >= 0,00005,
SL = extremo de la vela de retesteo -/+ 0,25 ATR, entrada de referencia = apertura de la vela siguiente, TP = 2R,
antigüedad máxima 270 000 ms, 60 velas de calentamiento, historial de 200 velas por símbolo.

Solo genera señales. No envía órdenes. Decisiones donde la especificación calla: research/ema20_3m/PREREGISTRO_RETEST.md.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import json
import math
from collections import deque

STRATEGY = "EMA20_RETEST_CORE"
VERSION = "1.0.0"
TIMEFRAME = "3m"
BAR_MS = 3 * 60 * 1000
EMA_N = 20
ATR_N = 14
PRIOR_OPPOSITE = 3
MAX_WAIT = 10
MAX_PEN_ATR = 0.5
SLOPE_LB = 5
SLOPE_MIN = 0.00005
SL_BUF_ATR = 0.25
RR = 2.0
MAX_AGE_MS = 270_000
MIN_BARS = 60
MAX_HISTORY = 200

IDLE, WAIT_L, WAIT_S, WARMUP = "IDLE", "WAITING_RETEST_LONG", "WAITING_RETEST_SHORT", "NEEDS_WARMUP"


class Engine:
    """Procesa velas cerradas de un símbolo y devuelve eventos. self.signals guarda cada señal por su identificador."""

    def __init__(self, symbol, timeframe=TIMEFRAME, sink=None, bar_ms=BAR_MS, sl_buf_atr=SL_BUF_ATR, rr=RR,
                 min_bars=MIN_BARS):
        # Los valores por defecto son los de la versión CORE. Otros valores solo los usa retest_plus (fuera de CORE).
        self.symbol, self.timeframe, self.sink = symbol, timeframe, sink
        self.bar_ms, self.sl_buf_atr, self.rr, self.min_bars = bar_ms, sl_buf_atr, rr, min_bars
        self.signals = {}            # signal_id -> dict
        self.used_ids = set()
        self.last_t = None
        self.pending = None          # señal confirmada esperando la apertura siguiente para fijar entrada y TP
        self._reset()

    # ------------------------------------------------------------ estado e indicadores
    def _reset(self):
        self.state = WARMUP
        self.n = 0
        self.hist = deque(maxlen=MAX_HISTORY)
        self.seed_c = []
        self.ema = None
        self.ema_hist = deque(maxlen=SLOPE_LB + 1)
        self.prev_c = None
        self.seed_tr = []
        self.atr = None
        self.side_hist = deque(maxlen=PRIOR_OPPOSITE)   # +1 cierre > EMA, -1 cierre < EMA, 0 igual o sin EMA
        self.wait = None
        self.pending = None

    def _update_indicators(self, o, h, l, c):
        self.n += 1
        if self.ema is None:
            self.seed_c.append(c)
            if len(self.seed_c) == EMA_N:
                self.ema = sum(self.seed_c) / EMA_N
        else:
            k = 2.0 / (EMA_N + 1)
            self.ema = c * k + self.ema * (1 - k)
        if self.prev_c is not None:
            tr = max(h - l, abs(h - self.prev_c), abs(l - self.prev_c))
            if self.atr is None:
                self.seed_tr.append(tr)
                if len(self.seed_tr) == ATR_N:
                    self.atr = sum(self.seed_tr) / ATR_N
            else:
                self.atr = (self.atr * (ATR_N - 1) + tr) / ATR_N
        self.prev_c = c
        self.ema_hist.append(self.ema)

    def slope(self):
        if len(self.ema_hist) < SLOPE_LB + 1 or self.ema_hist[0] is None or not self.ema:
            return None
        return (self.ema_hist[-1] - self.ema_hist[0]) / self.ema_hist[-1] / SLOPE_LB

    # ------------------------------------------------------------ entrada de velas
    def _emit(self, out, ev, t, **kw):
        e = {"event": ev, "symbol": self.symbol, "t": t, "state": self.state, **kw}
        out.append(e)
        if self.sink is not None:
            self.sink(e)

    @staticmethod
    def _valid(cd):
        try:
            o, h, l, c = (float(cd[x]) for x in ("o", "h", "l", "c"))
            v = float(cd.get("v", 0.0))
        except (KeyError, TypeError, ValueError):
            return False
        if not all(math.isfinite(x) for x in (o, h, l, c, v)) or min(o, h, l, c) <= 0 or v < 0:
            return False
        return h >= max(o, c, l) and l <= min(o, c, h)

    def process(self, cd, now_ms=None):
        """cd: {"t": apertura en ms, "o","h","l","c","v", "closed": bool, "symbol", "interval"}.
        now_ms: hora de proceso (por defecto, el cierre de la vela: en el backtest nada llega tarde)."""
        out = []
        t = cd.get("t")
        if not cd.get("closed", True):
            self._emit(out, "IGNORED_OPEN_CANDLE", t); return out
        if cd.get("symbol", self.symbol) != self.symbol or cd.get("interval", self.timeframe) != self.timeframe:
            self._emit(out, "IGNORED_MISMATCH", t); return out
        if not isinstance(t, int) or not self._valid(cd):
            self._emit(out, "IGNORED_INVALID", t); return out
        if self.last_t is not None and t <= self.last_t:
            self._emit(out, "IGNORED_DUPLICATE", t); return out
        if self.last_t is not None and t - self.last_t > self.bar_ms:
            dropped = self.wait is not None
            self._reset()
            self._emit(out, "DATA_GAP", t, gap_ms=t - self.last_t, wait_dropped=dropped)
        self.last_t = t
        o, h, l, c = (float(cd[x]) for x in ("o", "h", "l", "c"))

        if self.pending is not None:      # la apertura de esta vela es la entrada de referencia
            self._finish_plan(out, o, t)

        self._update_indicators(o, h, l, c)
        self.hist.append((t, o, h, l, c))
        ema, atr = self.ema, self.atr
        side = 0 if ema is None else (1 if c > ema else -1 if c < ema else 0)

        if self.state == WARMUP:
            if self.n >= self.min_bars and ema is not None and atr is not None and self.slope() is not None:
                self.state = IDLE
            self.side_hist.append(side)
            return out

        if self.state == IDLE:
            prior = list(self.side_hist)
            if len(prior) == PRIOR_OPPOSITE:
                if c > ema and all(s == -1 for s in prior):
                    self.state = WAIT_L
                    self.wait = {"dir": "LONG", "t": t, "px": c, "count": 0}
                    self._emit(out, "BREAKOUT", t, direction="LONG", price=c)
                elif c < ema and all(s == 1 for s in prior):
                    self.state = WAIT_S
                    self.wait = {"dir": "SHORT", "t": t, "px": c, "count": 0}
                    self._emit(out, "BREAKOUT", t, direction="SHORT", price=c)
        else:
            w = self.wait
            w["count"] += 1
            long_ = w["dir"] == "LONG"
            sl = self.slope()
            if (c <= ema) if long_ else (c >= ema):
                self._back_idle(out, "INVALIDATED", t)
            elif w["count"] > MAX_WAIT:
                self._back_idle(out, "EXPIRED", t)
            else:
                touch = (l <= ema and ema - l <= MAX_PEN_ATR * atr) if long_ else (h >= ema and h - ema <= MAX_PEN_ATR * atr)
                reject = c > o if long_ else c < o
                slope_ok = sl is not None and (sl >= SLOPE_MIN if long_ else -sl >= SLOPE_MIN)
                if touch and reject and slope_ok:
                    if self.accept(w["dir"], c):
                        self._confirm(out, w, t, h if not long_ else l, atr, sl, now_ms)
                    else:
                        self._back_idle(out, "FILTERED", t)
                elif touch and reject:
                    self._emit(out, "WEAK_SLOPE", t, direction=w["dir"], slope=sl)
        self.side_hist.append(side)
        return out

    def accept(self, direction, close):
        """Filtro extra de señales confirmadas. CORE no filtra nada; retest_plus lo redefine."""
        return True

    def _back_idle(self, out, ev, t):
        self.state = IDLE
        self._emit(out, ev, t, direction=self.wait["dir"], breakout_t=self.wait["t"], bars=self.wait["count"])
        self.wait = None

    def _confirm(self, out, w, t, extreme, atr, slope, now_ms):
        sid = f"{self.symbol}:{w['dir']}:{w['t']}"
        confirm_ms = t + self.bar_ms - 1
        now = confirm_ms if now_ms is None else now_ms
        self.state = IDLE
        self.wait = None
        if sid in self.used_ids:
            self._emit(out, "IGNORED_DUPLICATE", t, signal_id=sid); return
        self.used_ids.add(sid)
        if now - confirm_ms > MAX_AGE_MS:
            self._emit(out, "STALE_SIGNAL", t, signal_id=sid, age_ms=now - confirm_ms); return
        stop = extreme - self.sl_buf_atr * atr if w["dir"] == "LONG" else extreme + self.sl_buf_atr * atr
        sig = {"strategy": STRATEGY, "version": VERSION, "symbol": self.symbol, "timeframe": self.timeframe,
               "direction": w["dir"], "signal_id": sid, "breakout_time_ms": w["t"], "confirm_time_ms": confirm_ms,
               "reason": f"ruptura {w['dir']} + retesteo a {w['count']} velas con rechazo y pendiente {slope:.6f}",
               "stop_loss": stop, "entry_reference": None, "take_profit": None, "risk_reward": self.rr,
               "status": "CONFIRMED", "orders_sent": False}
        self.signals[sid] = sig
        self.pending = sid
        self._emit(out, "CONFIRMED", t, signal_id=sid, direction=w["dir"], stop_loss=stop)

    def _finish_plan(self, out, entry, t):
        sig = self.signals[self.pending]
        self.pending = None
        plan = make_plan(sig["direction"], entry, sig["stop_loss"], self.rr)
        if plan is None:
            sig["status"] = "REJECTED_PLAN"
        else:
            sig.update(entry_reference=entry, take_profit=plan["take_profit"], entry_time_ms=t)

    def alert_json(self, sid):
        s = self.signals[sid]
        keys = ("strategy", "version", "symbol", "timeframe", "direction", "signal_id", "entry_reference",
                "stop_loss", "take_profit", "risk_reward", "status", "orders_sent")
        return json.dumps({k: s[k] for k in keys}, ensure_ascii=False)


def make_plan(direction, entry, stop, rr=RR):
    """Entrada, SL y TP a rr·R (2R en CORE). None si el SL queda del lado equivocado (plan rechazado)."""
    r = abs(entry - stop)
    if direction == "LONG":
        tp = entry + rr * r
        ok = stop < entry < tp
    else:
        tp = entry - rr * r
        ok = tp < entry < stop
    return {"entry": entry, "stop_loss": stop, "take_profit": tp, "risk": r} if ok and r > 0 else None


# ------------------------------------------------------------------ backtest
def backtest(b, cost, start_t=None, end_t=None, engine=None, min_risk=0.0):
    """Recorre las velas de un par (dict de listas de radar.ema20.data.load). Una posición a la vez; sale por SL o TP.
    Solo cuentan las operaciones cuya entrada cae en [start_t, end_t). min_risk (fracción del precio): las señales con
    el SL más cerca se descartan (0 en CORE). Devuelve operaciones y contadores."""
    eng = engine or Engine(b["sym"])
    t, o, h, l, c = b["t"], b["o"], b["h"], b["l"], b["c"]
    trades, pos = [], None
    stats = {"senales": 0, "ignoradas_con_posicion": 0, "planes_rechazados": 0, "huecos": 0, "riesgo_insuficiente": 0}
    for k in range(len(t)):
        pend = eng.pending
        evs = eng.process({"t": t[k], "o": o[k], "h": h[k], "l": l[k], "c": c[k], "v": 0.0})
        stats["huecos"] += sum(1 for e in evs if e["event"] == "DATA_GAP")
        if pend is not None:                                      # plan fijado con la apertura de esta vela
            sig = eng.signals[pend]
            in_range = (start_t is None or t[k] >= start_t) and (end_t is None or t[k] < end_t)
            if in_range:
                stats["senales"] += 1
                if sig.get("entry_time_ms") != t[k] and sig["status"] != "REJECTED_PLAN":
                    stats["planes_rechazados"] += 1        # un hueco borró la espera antes de fijar la entrada
                elif sig["status"] == "REJECTED_PLAN":
                    stats["planes_rechazados"] += 1
                elif pos is not None:
                    stats["ignoradas_con_posicion"] += 1
                elif abs(o[k] - sig["stop_loss"]) / o[k] < min_risk:
                    stats["riesgo_insuficiente"] += 1
                else:
                    pos = {"dir": sig["direction"], "entry": o[k], "sl": sig["stop_loss"], "tp": sig["take_profit"],
                           "k0": k, "t_in": t[k], "id": sig["signal_id"]}
        if pos is not None:
            px, why = _exit_check(pos, o[k], h[k], l[k], k)
            if px is not None:
                trades.append(_close(pos, px, why, t[k], k, cost))
                pos = None
    if pos is not None:
        trades.append(_close(pos, c[-1], "fin", t[-1], len(t) - 1, cost))
    return trades, stats


def _exit_check(pos, o, h, l, k):
    first = k == pos["k0"]
    if pos["dir"] == "LONG":
        if not first and o <= pos["sl"]:
            return o, "stop"
        if not first and o >= pos["tp"]:
            return o, "objetivo"
        if l <= pos["sl"]:
            return pos["sl"], "stop"
        if h >= pos["tp"]:
            return pos["tp"], "objetivo"
    else:
        if not first and o >= pos["sl"]:
            return o, "stop"
        if not first and o <= pos["tp"]:
            return o, "objetivo"
        if h >= pos["sl"]:
            return pos["sl"], "stop"
        if l <= pos["tp"]:
            return pos["tp"], "objetivo"
    return None, None


def _close(pos, px, why, t_out, k, cost):
    e = pos["entry"]
    if pos["dir"] == "LONG":
        net = px * (1 - cost) / (e * (1 + cost)) - 1
        gross = px / e - 1
    else:
        net = (e * (1 - cost) - px * (1 + cost)) / (e * (1 + cost))
        gross = (e - px) / e
    risk = abs(e - pos["sl"]) / e
    return {"t_in": pos["t_in"], "t_out": t_out, "dir": pos["dir"], "net": net, "gross": gross, "why": why,
            "bars": k - pos["k0"] + 1, "risk_pct": risk * 100, "r_gross": gross / risk if risk else 0.0,
            "signal_id": pos["id"]}
