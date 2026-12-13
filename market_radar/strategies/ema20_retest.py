"""EMA20 Retest: motor de señales causal (vela cerrada a vela cerrada). Ver docs/market-radar/ema20-retest-spec.md.

Todos los parámetros son configurables y NO están optimizados.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Deque, Dict, List, Optional

from ..data.validation import interval_ms, validate_candle
from ..domain.models import Candle, DataValidationError

LONG, SHORT = "LONG", "SHORT"


class State(str, Enum):
    IDLE = "IDLE"
    WAITING_RETEST_LONG = "WAITING_RETEST_LONG"
    WAITING_RETEST_SHORT = "WAITING_RETEST_SHORT"
    NEEDS_WARMUP = "NEEDS_WARMUP"


class ParamsError(ValueError):
    pass


@dataclass(frozen=True)
class Ema20Params:
    interval: str = "3m"
    ema_period: int = 20
    atr_period: int = 14
    max_wait_candles: int = 10              # velas de espera tras la ruptura
    prior_bars_opposite: int = 3            # cierres previos al lado contrario para considerar "venía debajo/encima"
    max_penetration_atr: float = 0.5        # penetración máxima de la mecha a través de la EMA (en ATR)
    slope_lookback: int = 5
    min_slope_per_bar: float = 0.00005      # variación relativa de la EMA por vela (0,005 %); EMA horizontal < este valor
    sl_atr_buffer: float = 0.25             # buffer del stop tras el extremo del retesteo (en ATR)
    rr: float = 2.0
    max_signal_age_ms: int = 270_000        # 1,5 velas de 3 m
    min_candles: int = 60
    history: int = 200                      # velas conservadas por símbolo (memoria acotada)

    def __post_init__(self) -> None:
        interval_ms(self.interval)
        if self.ema_period < 2 or self.atr_period < 1 or self.max_wait_candles < 1 or self.prior_bars_opposite < 1:
            raise ParamsError("periodos/ventanas inválidos")
        if self.slope_lookback < 1 or self.min_slope_per_bar < 0 or self.max_penetration_atr < 0 or self.sl_atr_buffer < 0:
            raise ParamsError("umbrales negativos o inválidos")
        if self.rr <= 0 or self.max_signal_age_ms <= 0:
            raise ParamsError("rr y max_signal_age_ms deben ser positivos")
        if self.min_candles < max(self.ema_period, self.atr_period + 1) + max(self.slope_lookback, self.prior_bars_opposite):
            raise ParamsError("min_candles insuficiente para los indicadores")
        if self.history < self.min_candles:
            raise ParamsError("history debe ser >= min_candles")

    @property
    def interval_ms(self) -> int:
        return interval_ms(self.interval)


@dataclass(frozen=True)
class Signal:
    signal_id: str
    symbol: str
    direction: str
    ema: float
    atr: float
    breakout_price: float
    breakout_time_ms: int
    retest_price: float          # extremo del retesteo (mínimo LONG / máximo SHORT)
    retest_time_ms: int
    confirm_price: float         # cierre de la vela de confirmación
    confirm_time_ms: int         # close_time de la vela de confirmación
    stop_price: float
    reason: str


@dataclass(frozen=True)
class StrategyEvent:
    kind: str       # BREAKOUT | CONFIRMED | INVALIDATED | EXPIRED | STALE_SIGNAL | DATA_GAP | IGNORED_* | WEAK_SLOPE
    symbol: str
    time_ms: int
    detail: str = ""


@dataclass
class _Waiting:
    direction: str
    breakout_time: int
    breakout_price: float
    candles_seen: int = 0


class SymbolEngine:
    """Estado e indicadores incrementales de un símbolo. Memoria acotada (deque con `history`)."""

    def __init__(self, symbol: str, params: Ema20Params, on_event: Optional[Callable[[StrategyEvent], None]] = None):
        self.symbol, self.p, self._on_event = symbol, params, on_event
        self.state = State.IDLE
        self._candles: Deque[Candle] = deque(maxlen=params.history)
        self._ema: Deque[Optional[float]] = deque(maxlen=params.history)
        self._atr: Deque[Optional[float]] = deque(maxlen=params.history)
        self._seed: List[float] = []
        self._tr_seed: List[float] = []
        self._wait: Optional[_Waiting] = None
        self.last_open_ms: Optional[int] = None

    # ---- utilidades ----
    def _emit(self, kind: str, t: int, detail: str = "") -> None:
        if self._on_event:
            self._on_event(StrategyEvent(kind, self.symbol, t, detail))

    def _reset_all(self) -> None:
        self._candles.clear(); self._ema.clear(); self._atr.clear(); self._seed.clear(); self._tr_seed.clear()
        self._wait = None
        self.state = State.NEEDS_WARMUP

    @property
    def ready(self) -> bool:
        return len(self._candles) >= self.p.min_candles

    def _update_indicators(self, c: Candle) -> None:
        p = self.p
        prev = self._candles[-1] if self._candles else None
        self._candles.append(c)
        # EMA: semilla SMA con los primeros `ema_period` cierres; después recursión
        if len(self._seed) < p.ema_period:
            self._seed.append(c.close)
        if len(self._seed) < p.ema_period:
            self._ema.append(None)
        elif len(self._ema) == 0 or self._ema[-1] is None:
            self._ema.append(sum(self._seed) / p.ema_period)
        else:
            k = 2.0 / (p.ema_period + 1)
            self._ema.append(c.close * k + self._ema[-1] * (1 - k))
        # ATR de Wilder
        if prev is None:
            self._atr.append(None)
            return
        tr = max(c.high - c.low, abs(c.high - prev.close), abs(c.low - prev.close))
        if len(self._tr_seed) < p.atr_period:
            self._tr_seed.append(tr)
            self._atr.append(sum(self._tr_seed) / p.atr_period if len(self._tr_seed) == p.atr_period else None)
        else:
            self._atr.append((self._atr[-1] * (p.atr_period - 1) + tr) / p.atr_period)

    def _slope(self) -> Optional[float]:
        n = self.p.slope_lookback
        if len(self._ema) <= n:
            return None
        a, b = self._ema[-1], self._ema[-1 - n]
        if a is None or b is None or a <= 0:
            return None
        return (a - b) / a / n

    def _prior_all(self, side: str) -> bool:
        n = self.p.prior_bars_opposite
        if len(self._candles) < n + 1:
            return False
        for i in range(2, n + 2):
            e, c = self._ema[-i], self._candles[-i].close
            if e is None or (c >= e if side == LONG else c <= e):
                return False
        return True

    # ---- procesamiento ----
    def process(self, c: Candle, now_ms: Optional[int] = None) -> Optional[Signal]:
        """Procesa UNA vela. Devuelve una Signal solo si la vela confirma un retesteo vigente y fresco."""
        p = self.p
        if not c.closed:
            self._emit("IGNORED_OPEN_CANDLE", c.open_time_ms)
            return None
        if c.symbol != self.symbol or c.interval != p.interval:
            self._emit("IGNORED_MISMATCH", c.open_time_ms, f"{c.symbol}/{c.interval}")
            return None
        try:
            validate_candle(c)
        except DataValidationError as e:
            self._emit("IGNORED_INVALID", c.open_time_ms, str(e))
            return None
        if self.last_open_ms is not None:
            if c.open_time_ms <= self.last_open_ms:
                self._emit("IGNORED_DUPLICATE", c.open_time_ms)
                return None
            if c.open_time_ms - self.last_open_ms != p.interval_ms:
                self._emit("DATA_GAP", c.open_time_ms, f"último={self.last_open_ms}")
                self._reset_all()
        self.last_open_ms = c.open_time_ms
        self._update_indicators(c)
        if not self.ready or self._ema[-1] is None or self._atr[-1] is None:
            return None
        if self.state is State.NEEDS_WARMUP:
            self.state = State.IDLE

        ema, atr = self._ema[-1], self._atr[-1]
        sig = self._advance_wait(c, ema, atr, now_ms)
        if self._wait is None:
            self._detect_breakout(c, ema)
        return sig

    def _advance_wait(self, c: Candle, ema: float, atr: float, now_ms: Optional[int]) -> Optional[Signal]:
        w, p = self._wait, self.p
        if w is None:
            return None
        w.candles_seen += 1
        long = w.direction == LONG
        if (c.close <= ema) if long else (c.close >= ema):
            self._emit("INVALIDATED", c.open_time_ms, "cierre al lado contrario antes de confirmar")
            self._clear_wait()
            return None
        if w.candles_seen > p.max_wait_candles:
            self._emit("EXPIRED", c.open_time_ms, f"más de {p.max_wait_candles} velas")
            self._clear_wait()
            return None
        touch = (c.low <= ema) if long else (c.high >= ema)
        depth = (ema - c.low) if long else (c.high - ema)
        rejection = (c.close > c.open) if long else (c.close < c.open)
        if not (touch and depth <= p.max_penetration_atr * atr and rejection):
            return None
        slope = self._slope()
        if slope is None or (slope if long else -slope) < p.min_slope_per_bar:
            self._emit("WEAK_SLOPE", c.open_time_ms, f"pendiente={slope}")
            return None
        # confirmación: la espera termina siempre (una sola entrada por ruptura)
        self._clear_wait()
        if now_ms is not None and now_ms - c.close_time_ms > p.max_signal_age_ms:
            self._emit("STALE_SIGNAL", c.open_time_ms, f"antigüedad={now_ms - c.close_time_ms} ms")
            return None
        extreme = c.low if long else c.high
        stop = extreme - p.sl_atr_buffer * atr if long else extreme + p.sl_atr_buffer * atr
        sig = Signal(f"{self.symbol}:{w.direction}:{w.breakout_time}", self.symbol, w.direction, ema, atr,
                     w.breakout_price, w.breakout_time, extreme, c.open_time_ms, c.close, c.close_time_ms, stop,
                     "retest_ema20_rejection")
        self._emit("CONFIRMED", c.open_time_ms, sig.signal_id)
        return sig

    def _clear_wait(self) -> None:
        self._wait = None
        self.state = State.IDLE

    def _detect_breakout(self, c: Candle, ema: float) -> None:
        for side, crossed in ((LONG, c.close > ema), (SHORT, c.close < ema)):
            if crossed and self._prior_all(side):
                self._wait = _Waiting(side, c.open_time_ms, c.close)
                self.state = State.WAITING_RETEST_LONG if side == LONG else State.WAITING_RETEST_SHORT
                self._emit("BREAKOUT", c.open_time_ms, side)
                return

    # ---- persistencia ligera del estado de la espera ----
    def snapshot(self) -> Dict:
        w = self._wait
        return {"symbol": self.symbol, "state": self.state.value, "last_open_ms": self.last_open_ms,
                "wait": None if w is None else {"direction": w.direction, "breakout_time": w.breakout_time,
                                                 "breakout_price": w.breakout_price, "candles_seen": w.candles_seen}}

    @property
    def ema(self) -> Optional[float]:
        return self._ema[-1] if self._ema else None

    @property
    def atr(self) -> Optional[float]:
        return self._atr[-1] if self._atr else None


class Ema20RetestStrategy:
    """Multiplexa símbolos. Sin hilos: se alimenta desde un único consumidor asyncio/síncrono."""

    def __init__(self, params: Optional[Ema20Params] = None, on_event: Optional[Callable[[StrategyEvent], None]] = None):
        self.params = params or Ema20Params()
        self._on_event = on_event
        self.engines: Dict[str, SymbolEngine] = {}

    def engine(self, symbol: str) -> SymbolEngine:
        e = self.engines.get(symbol)
        if e is None:
            e = self.engines[symbol] = SymbolEngine(symbol, self.params, self._on_event)
        return e

    def on_candle(self, c: Candle, now_ms: Optional[int] = None) -> Optional[Signal]:
        return self.engine(c.symbol).process(c, now_ms)

    def drop(self, symbol: str) -> None:
        self.engines.pop(symbol, None)

    def reset_symbol(self, symbol: str) -> None:
        """Tras reconexión: descarta estado e indicadores; se reconstruyen reproduciendo velas REST."""
        self.engines.pop(symbol, None)
