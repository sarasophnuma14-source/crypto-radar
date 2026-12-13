"""Alimentación de velas cerradas: deduplicación, huecos, datos atrasados y recuperación REST tras desconexiones.

Sin hilos propios. Memoria acotada: el estado por símbolo vive en deques con `history` velas (ver SymbolEngine).
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Set

from ..connectors.binance.errors import ConnectorError
from ..connectors.binance.streams import KlineEvent, StreamReset
from ..domain.models import Candle
from ..logging_utils import get_logger, log_event
from ..strategies.ema20_retest import Ema20RetestStrategy, Signal

FetchKlines = Callable[[str, int], List[Candle]]


class CandleFeed:
    def __init__(self, strategy: Ema20RetestStrategy, fetch_klines: FetchKlines, on_signal: Callable[[Signal], None],
                 now_ms: Callable[[], int] = lambda: int(time.time() * 1000), max_stale_bars: float = 2.5):
        self.strategy, self._fetch, self._on_signal, self._now = strategy, fetch_klines, on_signal, now_ms
        self.max_stale_bars = max_stale_bars
        self.tracked: Set[str] = set()
        self.needs_resync: Set[str] = set()
        self.last_price: Dict[str, float] = {}
        self.stats = {"closed": 0, "duplicates": 0, "resyncs": 0, "resets": 0, "resync_errors": 0, "signals": 0}
        self._log = get_logger("runtime.feed")

    # ---- universo ----
    def set_symbols(self, symbols: List[str]) -> None:
        new = set(symbols)
        for gone in self.tracked - new:
            self.strategy.drop(gone); self.needs_resync.discard(gone); self.last_price.pop(gone, None)
        self.needs_resync |= {s for s in new if s not in self.tracked}
        self.tracked = new

    # ---- eventos ----
    def on_event(self, ev) -> None:
        if isinstance(ev, StreamReset):
            self.stats["resets"] += 1
            self.needs_resync |= self.tracked
            log_event(self._log, 30, "stream_reset", reason=ev.reason, symbols=len(self.tracked))
        elif isinstance(ev, KlineEvent):
            self.on_candle(ev.candle)

    def on_candle(self, c: Candle) -> None:
        if c.symbol not in self.tracked:
            return
        self.last_price[c.symbol] = c.close
        if not c.closed:
            return                                   # NUNCA se opera con velas en formación
        self.stats["closed"] += 1
        eng = self.strategy.engine(c.symbol)
        step = self.strategy.params.interval_ms
        behind = eng.last_open_ms is not None and c.open_time_ms - eng.last_open_ms > step
        if c.symbol in self.needs_resync or behind:
            self.resync(c.symbol)
        self._deliver(self.strategy.on_candle(c, self._now()))

    def _deliver(self, sig: Optional[Signal]) -> None:
        if sig is not None:
            self.stats["signals"] += 1
            self._on_signal(sig)

    # ---- recuperación REST ----
    def resync(self, symbol: str) -> bool:
        """Repone el estado reproduciendo velas CERRADAS de REST. Los ids de señal deterministas y el almacén evitan duplicados."""
        try:
            candles = self._fetch(symbol, self.strategy.params.history + 1)
        except ConnectorError as e:
            self.stats["resync_errors"] += 1
            log_event(self._log, 40, "resync_failed", symbol=symbol, error=str(e))
            return False
        now = self._now()
        closed = sorted((c for c in candles if c.closed and c.close_time_ms < now), key=lambda c: c.open_time_ms)
        events = []
        for c in closed:
            events.append(self.strategy.on_candle(replace(c, closed=True), now))
        self.needs_resync.discard(symbol)
        self.stats["resyncs"] += 1
        for ev in events:    # las señales se entregan con el feed ya sano
            self._deliver(ev)
        return True

    def resync_pending(self, max_n: int = 20) -> int:
        """Procesa un lote acotado de resincronizaciones (control de consumo REST)."""
        done = 0
        for s in sorted(self.needs_resync)[:max_n]:
            done += self.resync(s)
        return done

    # ---- salud ----
    def stale_symbols(self) -> List[str]:
        now, step = self._now(), self.strategy.params.interval_ms
        out = []
        for s in self.tracked:
            e = self.strategy.engines.get(s)
            if e is None or e.last_open_ms is None or now - (e.last_open_ms + step) > self.max_stale_bars * step:
                out.append(s)
        return out

    def health(self) -> dict:
        return {"tracked": len(self.tracked), "pending_resync": len(self.needs_resync), "stale": len(self.stale_symbols()),
                "engines": len(self.strategy.engines), **self.stats}

    @property
    def healthy(self) -> bool:
        return not self.needs_resync and not self.stale_symbols()
