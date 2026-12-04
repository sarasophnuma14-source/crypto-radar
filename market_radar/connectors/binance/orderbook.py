"""Libro de órdenes local con validación de secuencia, según el procedimiento oficial de Binance USDⓈ-M Futures
("How to manage a local order book correctly"):

1. Abrir el stream <symbol>@depth y almacenar eventos en búfer.
2. Pedir snapshot REST /fapi/v1/depth.
3. Descartar eventos con u < lastUpdateId.
4. El primer evento aplicado debe cumplir U <= lastUpdateId <= u.
5. Cada evento posterior debe cumplir pu == u del evento anterior; si no, reiniciar desde el paso 2.
6. Las cantidades son absolutas por nivel; cantidad 0 elimina el nivel.
"""
from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional, Tuple

from ...domain.models import OrderBookSnapshot
from .errors import OrderBookDesync
from .streams import DepthUpdateEvent


class BookState(str, Enum):
    EMPTY = "EMPTY"        # sin snapshot: los eventos se almacenan en búfer
    SYNCED = "SYNCED"
    DESYNCED = "DESYNCED"  # secuencia rota: no usar el libro hasta un nuevo snapshot


class LocalOrderBook:
    def __init__(self, symbol: str, max_buffer: int = 5000):
        self.symbol = symbol
        self._max_buffer = max_buffer
        self.reset()

    def reset(self) -> None:
        self.state = BookState.EMPTY
        self._bids: Dict[float, float] = {}
        self._asks: Dict[float, float] = {}
        self._buffer: List[DepthUpdateEvent] = []
        self._snapshot_id: Optional[int] = None
        self._last_u: Optional[int] = None
        self.last_update_ms: Optional[int] = None

    @property
    def usable(self) -> bool:
        return self.state is BookState.SYNCED and bool(self._bids) and bool(self._asks)

    def _desync(self, why: str) -> OrderBookDesync:
        self.state = BookState.DESYNCED
        return OrderBookDesync(f"{self.symbol}: {why}")

    def on_event(self, ev: DepthUpdateEvent) -> None:
        if ev.symbol != self.symbol:
            return
        if self.state is BookState.DESYNCED:
            raise OrderBookDesync(f"{self.symbol}: libro desincronizado; requiere nuevo snapshot")
        if self.state is BookState.EMPTY:
            if len(self._buffer) >= self._max_buffer:
                raise self._desync("búfer de eventos desbordado antes del snapshot")
            self._buffer.append(ev)
            return
        self._apply_checked(ev)

    def apply_snapshot(self, snap: OrderBookSnapshot) -> None:
        if snap.symbol != self.symbol:
            raise ValueError("snapshot de otro símbolo")
        buffered = self._buffer
        self.reset()
        self._bids = {l.price: l.qty for l in snap.bids if l.qty > 0}
        self._asks = {l.price: l.qty for l in snap.asks if l.qty > 0}
        self._snapshot_id = snap.last_update_id
        self.state = BookState.SYNCED
        self.last_update_ms = snap.event_time_ms
        for ev in buffered:
            if ev.final_id < snap.last_update_id:
                continue
            self._apply_checked(ev)

    def _apply_checked(self, ev: DepthUpdateEvent) -> None:
        if self._last_u is None:
            assert self._snapshot_id is not None
            if ev.final_id < self._snapshot_id:
                return  # evento previo al snapshot
            if not (ev.first_id <= self._snapshot_id <= ev.final_id):
                raise self._desync(f"primer evento no cubre snapshot (U={ev.first_id}, u={ev.final_id}, "
                                   f"lastUpdateId={self._snapshot_id})")
        elif ev.prev_final_id != self._last_u:
            raise self._desync(f"hueco de secuencia (pu={ev.prev_final_id} != u previo={self._last_u})")
        for lv in ev.bids:
            self._set(self._bids, lv.price, lv.qty)
        for lv in ev.asks:
            self._set(self._asks, lv.price, lv.qty)
        self._last_u = ev.final_id
        self.last_update_ms = ev.event_time_ms
        if self._bids and self._asks and max(self._bids) >= min(self._asks):
            raise self._desync("libro cruzado (best bid >= best ask)")

    @staticmethod
    def _set(side: Dict[float, float], price: float, qty: float) -> None:
        if qty == 0:
            side.pop(price, None)
        else:
            side[price] = qty

    # ---- consulta ----
    def best_bid(self) -> Optional[Tuple[float, float]]:
        return (max(self._bids), self._bids[max(self._bids)]) if self._bids else None

    def best_ask(self) -> Optional[Tuple[float, float]]:
        return (min(self._asks), self._asks[min(self._asks)]) if self._asks else None

    def top(self, n: int = 10) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
        bids = sorted(self._bids.items(), reverse=True)[:n]
        asks = sorted(self._asks.items())[:n]
        return bids, asks
