"""Backtester cronológico de EMA20 Retest (Fase H).

Garantías anti-sesgo (cada una cubierta por tests):
- Las velas se procesan en orden cronológico estricto (multi-símbolo mezclado por tiempo de apertura).
- La señal nace al CIERRE de la vela de confirmación t; la entrada es la APERTURA de la vela t+1 (nunca el cierre de t).
- Si t+1 no es contigua (hueco de datos) la señal se descarta.
- El tamaño se calcula con el patrimonio REALIZADO conocido en el momento de entrar, con el mismo `build_plan` que el bot.
- Comisiones y slippage se aplican a la entrada y a la salida (también a TP: se asume orden de mercado disparada).
- Si en una misma vela se tocan stop y TP se asume el STOP (peor caso). Un hueco que supera el stop se ejecuta a la apertura.
- Funding: se liquida en cada instante de funding atravesado por una posición abierta (nocional = cantidad × apertura de la
  vela que lo contiene, aproximando el mark price). El que paga es el largo si la tasa > 0 y el corto si < 0.
- Universo punto-en-el-tiempo: `lifespans` (alta/baja por símbolo) y filtro de volumen 24 h calculado SOLO con velas pasadas.
  Una baja (delisting) cierra la posición abierta a la última vela disponible con motivo DELISTED.
- No hay optimizador: los parámetros son fijos y se evalúan por tramos temporales (desarrollo / validación / OOS).
  El tramo OOS permanece oculto salvo `reveal_oos=True`.
"""
from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field, replace
from bisect import bisect_left
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ..domain.models import Candle, Instrument, Universe
from ..risk.manager import RiskManager, RiskParams, SizingPlan, build_plan
from ..strategies.ema20_retest import Ema20Params, Ema20RetestStrategy, Signal

# Régimen de volatilidad por ATR/precio en la señal. Umbrales FIJOS (no ajustados con resultados).
VOL_LOW, VOL_HIGH = 0.0015, 0.004


@dataclass(frozen=True)
class BacktestConfig:
    initial_equity: float = 10_000.0
    max_hold_bars: int = 240            # 12 h en 3 m; salida forzada al cierre
    strategy: Ema20Params = field(default_factory=Ema20Params)
    risk: RiskParams = field(default_factory=RiskParams)
    min_quote_volume_24h: float = 0.0          # 0 = desactivado; con datos reales usar el mismo umbral que el bot (10 M)
    slippage_bps_by_symbol: Dict[str, float] = field(default_factory=dict)   # slippage MEDIDO por símbolo (override)


@dataclass(frozen=True)
class Trade:
    signal_id: str
    symbol: str
    direction: str
    entry_time_ms: int
    exit_time_ms: int
    entry: float
    exit: float
    stop: float
    take_profit: float
    qty: float
    risk_money: float
    fees: float
    slippage: float
    gross_pnl: float
    net_pnl: float
    r_multiple: float
    exit_reason: str            # STOP | TAKE_PROFIT | TIMEOUT | END_OF_DATA
    vol_regime: str
    ema20: float
    breakout_price: float
    retest_price: float
    confirm_price: float
    bars_held: int
    funding: float = 0.0        # ya incluido en net_pnl (negativo = pagado)
    slippage_entry: float = 0.0   # parte de `slippage` correspondiente a la entrada
    slippage_exit: float = 0.0    # parte correspondiente a la salida


@dataclass
class _Open:
    sig: Signal
    plan: SizingPlan
    entry: float
    entry_time_ms: int
    entry_fee: float
    bars: int = 0
    funding: float = 0.0


def make_instrument(symbol: str, tick: str = "0.01", step: str = "0.001", min_qty: str = "0.001",
                    min_notional: str = "5") -> Instrument:
    return Instrument(symbol, symbol, "PERPETUAL", "TRADING", symbol[:-4], "USDT", "USDT", 2, 3, Decimal(tick), Decimal(step),
                      Decimal(min_qty), Decimal("100000"), Decimal(min_notional), None, None, None, Universe.CRYPTO_PERP)


def vol_regime(atr: float, price: float) -> str:
    r = atr / price if price > 0 else float("nan")
    if not math.isfinite(r):
        return "UNKNOWN"
    return "LOW" if r < VOL_LOW else ("HIGH" if r > VOL_HIGH else "MID")


class Ema20Backtester:
    def __init__(self, instruments: Dict[str, Instrument], cfg: Optional[BacktestConfig] = None,
                 funding: Optional[Dict[str, Sequence[Tuple[int, float]]]] = None,
                 lifespans: Optional[Dict[str, Tuple[int, Optional[int]]]] = None):
        self.cfg = cfg or BacktestConfig()
        self.funding = {k: sorted(v) for k, v in (funding or {}).items()}
        self.lifespans = lifespans or {}
        self._qv: Dict[str, deque] = {}
        self._last: Dict[str, Candle] = {}
        self._delisted: set = set()
        self._rp_cache: Dict[str, RiskParams] = {}
        self.inst = instruments
        self.strategy = Ema20RetestStrategy(self.cfg.strategy)
        self.risk = RiskManager(self.cfg.risk)
        self.equity = self.cfg.initial_equity
        self.trades: List[Trade] = []
        self.equity_curve: List[Tuple[int, float]] = [(0, self.cfg.initial_equity)]
        self.rejections: Dict[str, int] = {}
        self._pending: Dict[str, Signal] = {}
        self._open: Dict[str, _Open] = {}
        self._last_t = -1

    def _rp(self, sym: str) -> RiskParams:
        bps = self.cfg.slippage_bps_by_symbol.get(sym)
        if bps is None:
            return self.cfg.risk
        if sym not in self._rp_cache:
            self._rp_cache[sym] = replace(self.cfg.risk, slippage_bps=bps)
        return self._rp_cache[sym]

    # ---- API ----
    def run(self, candles: Iterable[Candle]) -> List[Trade]:
        last: Dict[str, Candle] = {}
        for c in sorted((c for c in candles if c.closed), key=lambda c: (c.open_time_ms, c.symbol)):
            self.on_candle(c)
            last[c.symbol] = c
        for sym, o in list(self._open.items()):     # posiciones abiertas al terminar los datos
            self._close(o, last[sym].close, last[sym].close_time_ms, "END_OF_DATA", slip=True)
        return self.trades

    def on_candle(self, c: Candle) -> None:
        if c.open_time_ms < self._last_t:
            raise ValueError("velas fuera de orden cronológico")
        self._last_t = c.open_time_ms
        sym = c.symbol
        if sym in self._delisted:
            return
        span = self.lifespans.get(sym)
        if span is not None and c.open_time_ms < span[0]:
            return                              # aún no listado: el universo es punto-en-el-tiempo
        q = self._qv.setdefault(sym, deque(maxlen=480))
        sig = self._pending.pop(sym, None)
        if sig is not None and c.open_time_ms == sig.confirm_time_ms + 1:
            self._try_enter(sig, c)             # entrada a la APERTURA de la vela siguiente
        o = self._open.get(sym)
        if o is not None:
            self._manage(o, c)
        s = self.strategy.on_candle(c, c.close_time_ms + 1)     # solo ve velas ya cerradas
        q.append(c.quote_volume)                                # el volumen incluye esta vela ya cerrada (causal)
        self._last[sym] = c
        if s is not None and sym not in self._open:
            if self.cfg.min_quote_volume_24h > 0 and (len(q) < 480 or sum(q) < self.cfg.min_quote_volume_24h):
                self._reject("LOW_LIQUIDITY_AT_SIGNAL")
            else:
                self._pending[sym] = s
        if span is not None and span[1] is not None and c.close_time_ms + 1 >= span[1]:     # baja del contrato
            self._delisted.add(sym)
            self._pending.pop(sym, None)
            o = self._open.get(sym)
            if o is not None:
                self._close(o, c.close, c.close_time_ms, "DELISTED", slip=True)

    # ---- entrada ----
    def _try_enter(self, sig: Signal, c: Candle) -> None:
        inst = self.inst.get(sig.symbol)
        plan = build_plan(sig.symbol, sig.direction, c.open, sig.stop_price, self.equity, inst, self._rp(sig.symbol))
        if not isinstance(plan, SizingPlan):
            return self._reject(plan.reason)
        rej = self.risk.check_entry(plan, self.equity, self.equity, c.open_time_ms)
        if rej is not None:
            return self._reject(rej.reason)
        entry = float(plan.entry_effective)
        fee = float(plan.quantity) * entry * self._rp(sig.symbol).taker_fee_bps / 1e4
        self.risk.record_open(sig.symbol, plan.notional)
        self._open[sig.symbol] = _Open(sig, plan, entry, c.open_time_ms, fee)

    def _reject(self, code: str) -> None:
        self.rejections[code] = self.rejections.get(code, 0) + 1

    # ---- gestión de la posición ----
    def _manage(self, o: _Open, c: Candle) -> None:
        o.bars += 1
        long = o.sig.direction == "LONG"
        fl = self.funding.get(o.sig.symbol)
        if fl:
            i = bisect_left(fl, (c.open_time_ms, float("-inf")))
            while i < len(fl) and fl[i][0] <= c.close_time_ms:
                ft, rate = fl[i]
                if ft >= o.entry_time_ms:
                    o.funding -= (rate if long else -rate) * float(o.plan.quantity) * c.open
                i += 1
        stop, tp = float(o.plan.stop_price), float(o.plan.take_profit)
        # hueco a través del stop: se ejecuta a la apertura (peor que el stop)
        if (long and c.open <= stop) or (not long and c.open >= stop):
            return self._close(o, c.open, c.close_time_ms, "STOP", slip=True)
        hit_stop = c.low <= stop if long else c.high >= stop
        hit_tp = c.high >= tp if long else c.low <= tp
        if hit_stop:                            # ambiguo dentro de la vela -> se asume el stop primero
            return self._close(o, stop, c.close_time_ms, "STOP", slip=True)
        if hit_tp:
            return self._close(o, tp, c.close_time_ms, "TAKE_PROFIT", slip=True)
        if o.bars >= self.cfg.max_hold_bars:
            return self._close(o, c.close, c.close_time_ms, "TIMEOUT", slip=True)

    def _close(self, o: _Open, price: float, t: int, reason: str, slip: bool) -> None:
        long = o.sig.direction == "LONG"
        rp = self._rp(o.sig.symbol)
        k = rp.slippage_bps / 1e4 if slip else 0.0
        fill = price * (1 - k) if long else price * (1 + k)
        qty = float(o.plan.quantity)
        gross = (fill - o.entry) * qty if long else (o.entry - fill) * qty
        exit_fee = qty * fill * rp.taker_fee_bps / 1e4
        fees = o.entry_fee + exit_fee
        net = gross - fees + o.funding
        ref_entry = float(o.plan.entry_ref)
        slip_in, slip_out = abs(o.entry - ref_entry) * qty, abs(fill - price) * qty
        slippage = slip_in + slip_out
        risk = o.plan.est_risk
        self.trades.append(Trade(
            o.sig.signal_id, o.sig.symbol, o.sig.direction, o.entry_time_ms, t, o.entry, fill, float(o.plan.stop_price),
            float(o.plan.take_profit), qty, risk, fees, slippage, gross, net, net / risk if risk > 0 else float("nan"),
            reason, vol_regime(o.sig.atr, o.sig.confirm_price), o.sig.ema, o.sig.breakout_price, o.sig.retest_price,
            o.sig.confirm_price, o.bars, o.funding, slip_in, slip_out))
        self.equity += net
        self.equity_curve.append((t, self.equity))
        self.risk.record_close(o.sig.symbol, net, t)
        self._open.pop(o.sig.symbol, None)


# ======================= métricas =======================
def metrics(trades: Sequence[Trade], initial_equity: float = 10_000.0) -> Dict:
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gp, gl = sum(t.net_pnl for t in wins), -sum(t.net_pnl for t in losses)
    eq, peak, mdd = initial_equity, initial_equity, 0.0
    for t in sorted(trades, key=lambda t: t.exit_time_ms):
        eq += t.net_pnl
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak)
    avg_w = gp / len(wins) if wins else 0.0
    avg_l = gl / len(losses) if losses else 0.0
    return {
        "trades": n, "win_rate": len(wins) / n,
        "profit_factor": (gp / gl) if gl > 0 else (float("inf") if gp > 0 else float("nan")),
        "expectancy_money": sum(t.net_pnl for t in trades) / n,
        "expectancy_r": sum(t.r_multiple for t in trades) / n,
        "max_drawdown": mdd,
        "net_pnl": sum(t.net_pnl for t in trades),
        "net_return": sum(t.net_pnl for t in trades) / initial_equity,
        "realized_rr": (avg_w / avg_l) if avg_l > 0 else float("nan"),
        "funding": sum(t.funding for t in trades), "fees": sum(t.fees for t in trades), "slippage": sum(t.slippage for t in trades),
        "slippage_entry": sum(t.slippage_entry for t in trades), "slippage_exit": sum(t.slippage_exit for t in trades),
    }


def breakdown(trades: Sequence[Trade], key, initial_equity: float = 10_000.0) -> Dict[str, Dict]:
    groups: Dict[str, List[Trade]] = {}
    for t in trades:
        groups.setdefault(str(key(t)), []).append(t)
    return {k: metrics(v, initial_equity) for k, v in sorted(groups.items())}


def bootstrap_ci(values: Sequence[float], n_boot: int = 2000, alpha: float = 0.05, seed: int = 7) -> Tuple[float, float]:
    """IC por bootstrap de la media. Semilla fija => reproducible."""
    if len(values) < 2:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    k = len(values)
    means = sorted(sum(values[rng.randrange(k)] for _ in range(k)) / k for _ in range(n_boot))
    return means[int(n_boot * alpha / 2)], means[int(n_boot * (1 - alpha / 2)) - 1]


# ======================= segmentación y validación =======================
def split_times(t_min: int, t_max: int, frac: Tuple[float, float, float] = (0.6, 0.2, 0.2)) -> Tuple[int, int]:
    if abs(sum(frac) - 1) > 1e-9 or min(frac) <= 0:
        raise ValueError("fracciones inválidas")
    span = t_max - t_min
    return t_min + int(span * frac[0]), t_min + int(span * (frac[0] + frac[1]))


def segment(trades: Sequence[Trade], t_min: int, t_max: int, frac=(0.6, 0.2, 0.2)) -> Dict[str, List[Trade]]:
    """Asigna cada operación por su instante de ENTRADA. Segmentos disjuntos y ordenados en el tiempo."""
    c1, c2 = split_times(t_min, t_max, frac)
    seg = {"development": [], "validation": [], "oos": []}
    for t in trades:
        seg["development" if t.entry_time_ms < c1 else "validation" if t.entry_time_ms < c2 else "oos"].append(t)
    return seg


def walk_forward(trades: Sequence[Trade], t_min: int, t_max: int, windows: int = 5, initial_equity: float = 10_000.0) -> List[Dict]:
    """Ventanas consecutivas con parámetros FIJOS (no hay reajuste): mide estabilidad temporal, no optimiza."""
    step = (t_max - t_min) / windows
    out = []
    for i in range(windows):
        a, b = t_min + step * i, t_min + step * (i + 1)
        ts = [t for t in trades if a <= t.entry_time_ms < b or (i == windows - 1 and t.entry_time_ms == t_max)]
        m = metrics(ts, initial_equity)
        m["window"] = i
        out.append(m)
    return out


def verdict(trades: Sequence[Trade], min_trades: int = 100) -> Dict:
    """Veredicto conservador. Nunca declara 'ventaja probada'; win rate por sí solo no cuenta."""
    n = len(trades)
    if n < min_trades:
        return {"verdict": "INCONCLUSIVE", "reason": f"{n} operaciones < mínimo {min_trades}"}
    r = [t.r_multiple for t in trades]
    lo, hi = bootstrap_ci(r)
    pf = metrics(trades)["profit_factor"]
    if lo > 0 and pf > 1:
        v = "POSITIVE_EVIDENCE_NOT_PROOF"
    elif hi < 0:
        v = "NEGATIVE_EXPECTANCY"
    else:
        v = "NO_EVIDENCE_OF_EDGE"
    return {"verdict": v, "n": n, "expectancy_r_ci95": (lo, hi), "profit_factor": pf}


def full_report(trades: Sequence[Trade], t_min: int, t_max: int, initial_equity: float = 10_000.0,
                reveal_oos: bool = False, min_trades: int = 100) -> Dict:
    seg = segment(trades, t_min, t_max)
    rep: Dict = {}
    for name in ("development", "validation") + (("oos",) if reveal_oos else ()):
        ts = seg[name]
        rep[name] = {"metrics": metrics(ts, initial_equity), "verdict": verdict(ts, min_trades),
                     "by_direction": breakdown(ts, lambda t: t.direction, initial_equity),
                     "by_symbol": breakdown(ts, lambda t: t.symbol, initial_equity),
                     "by_vol_regime": breakdown(ts, lambda t: t.vol_regime, initial_equity)}
    if not reveal_oos:
        rep["oos"] = "OCULTO: no se evalúa hasta fijar parámetros (reveal_oos=True, una sola vez)"
    rep["overall_metrics"] = metrics([t for k in ("development", "validation") for t in seg[k]], initial_equity)
    rep["walk_forward"] = walk_forward([t for k in ("development", "validation") for t in seg[k]], t_min,
                                       split_times(t_min, t_max)[1], 4, initial_equity)
    return rep


# ======================= datos =======================
def synthetic_candles(symbol: str, n: int, seed: int, start_ms: int = 0, price: float = 100.0,
                      drift: float = 0.0, vol: float = 0.002) -> List[Candle]:
    """Camino aleatorio con volatilidad por regímenes. NO son datos de mercado: sirve para probar el motor, no para medir ventaja."""
    rng = random.Random(seed)
    out, p, v = [], price, vol
    for i in range(n):
        if i % 500 == 0:
            v = vol * rng.choice((0.5, 1.0, 2.0))
        o = p
        c = o * math.exp(drift + v * rng.gauss(0, 1))
        h = max(o, c) * (1 + abs(rng.gauss(0, v / 2)))
        l = min(o, c) * (1 - abs(rng.gauss(0, v / 2)))
        t = start_ms + i * 180_000
        out.append(Candle(symbol, "3m", t, t + 179_999, round(o, 4), round(h, 4), round(l, 4), round(c, 4), 10.0, 1000.0, 5, 5.0, 500.0, True))
        p = c
    return out


def load_csv(path: str, symbol: str) -> List[Candle]:
    """CSV: open_time_ms,open,high,low,close,volume[,quote_volume] (velas cerradas de 3 m)."""
    import csv
    out = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            t = int(r["open_time_ms"])
            out.append(Candle(symbol, "3m", t, t + 179_999, float(r["open"]), float(r["high"]), float(r["low"]),
                              float(r["close"]), float(r.get("volume", 0) or 0), float(r.get("quote_volume", 0) or 0), 0, 0.0, 0.0, True))
    return out


def fetch_history(rest, symbol: str, start_ms: int, end_ms: int) -> List[Candle]:
    """Descarga paginada por REST pública (requiere red). Solo velas cerradas."""
    out, cur = [], start_ms
    while cur < end_ms:
        batch = rest.klines(symbol, "3m", limit=1500, start_ms=cur, end_ms=end_ms)
        batch = [c for c in batch if c.closed]
        if not batch:
            break
        out.extend(batch)
        cur = batch[-1].open_time_ms + 180_000
    return out
