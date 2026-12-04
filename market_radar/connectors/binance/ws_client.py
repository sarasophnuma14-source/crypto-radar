"""Cliente WebSocket público con reconexión controlada, detección de datos obsoletos y backpressure.

- Solo streams públicos (/public y /market) construidos por `streams.build_url`; no existe ruta /private ni listenKey.
- Reconexión con backoff exponencial + jitter; reconexión planificada antes del límite de 24 h de la conexión.
- Sin mensajes durante `ws_stale_after_s` -> la conexión se considera obsoleta y se reinicia.
- Cola acotada: si el consumidor no da abasto NO se descartan eventos en silencio (rompería el libro): se cuenta el
  desbordamiento, se vacía la cola y se fuerza reconexión + StreamReset.
- Tras cada desconexión se emite StreamReset: los consumidores deben reiniciar libros/secuencias.
- `entries_allowed` es False mientras no haya conexión fresca (una desconexión bloquea nuevas entradas).
"""
from __future__ import annotations

import asyncio
import inspect
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Union

from ...config import Settings, assert_live_disabled
from ...domain.models import DataValidationError
from ...logging_utils import get_logger, log_event
from .errors import StreamError
from .streams import AggTradeEvent, Event, SequenceTracker, StreamReset, build_url, decode_message, route_for

Handler = Callable[[Event], Union[None, Awaitable[None]]]
STABLE_AFTER_S = 30.0


@dataclass
class StreamHealth:
    connected: bool = False
    connections: int = 0
    reconnects: int = 0
    stale_reconnects: int = 0
    overflow_reconnects: int = 0
    planned_reconnects: int = 0
    messages: int = 0
    parse_errors: int = 0
    duplicates: int = 0
    out_of_order: int = 0
    seq_gaps: int = 0
    last_message_at: Optional[float] = None
    last_latency_ms: Optional[float] = None
    last_error: Optional[str] = None
    gap_symbols: set = field(default_factory=set)


def _default_connect(url: str):
    import websockets  # dependencia aislada: market_radar/requirements.txt
    return websockets.connect(url, ping_interval=20, ping_timeout=20, max_size=2 ** 22, open_timeout=10)


class MarketStream:
    def __init__(self, streams: List[str], on_event: Handler, settings: Optional[Settings] = None,
                 connect: Callable[[str], Any] = _default_connect, clock: Callable[[], float] = time.monotonic,
                 now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, rng: Optional[random.Random] = None,
                 max_reconnects: Optional[int] = None):
        assert_live_disabled()
        self.settings = settings or Settings()
        if not streams or len(streams) > self.settings.ws_max_streams:
            raise StreamError(f"número de streams fuera de 1..{self.settings.ws_max_streams}")
        routes = {route_for(s) for s in streams}
        if len(routes) != 1:
            raise StreamError("una conexión solo puede usar una ruta (/public o /market); crea una por ruta")
        self.route = routes.pop()
        self.streams = list(streams)
        self.url = build_url(self.settings.ws_base_url, self.route, self.streams)
        self._on_event, self._connect, self._clock, self._now_ms = on_event, connect, clock, now_ms
        self._sleep, self._rng, self._max_reconnects = sleep, rng or random.Random(), max_reconnects
        self.health = StreamHealth()
        self._seq = SequenceTracker()
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=self.settings.ws_queue_size)
        self._log = get_logger("binance.ws", self.settings.log_level)

    @property
    def entries_allowed(self) -> bool:
        h = self.health
        return bool(h.connected and h.last_message_at is not None
                    and self._clock() - h.last_message_at <= self.settings.ws_stale_after_s)

    async def run(self, stop: Optional[asyncio.Event] = None) -> None:
        stop = stop or asyncio.Event()
        consumer = asyncio.create_task(self._consume(stop))
        attempt = 0
        try:
            while not stop.is_set():
                started = self._clock()
                reason = await self._session(stop)
                self.health.connected = False
                if stop.is_set():
                    break
                self.health.reconnects += 1
                self._emit(StreamReset(reason))
                if self._max_reconnects is not None and self.health.reconnects > self._max_reconnects:
                    raise StreamError(f"máximo de reconexiones excedido ({reason})")
                attempt = 0 if self._clock() - started >= STABLE_AFTER_S else attempt + 1
                delay = 0.0 if reason in ("planned",) else min(30.0, 1.0 * 2 ** min(attempt, 5)) * (0.5 + self._rng.random() / 2)
                log_event(self._log, 30, "ws_reconnect", reason=reason, delay_s=round(delay, 2), route=self.route)
                if delay:
                    await self._sleep(delay)
        finally:
            consumer.cancel()
            try:
                await consumer
            except asyncio.CancelledError:
                pass

    async def _session(self, stop: asyncio.Event) -> str:
        s = self.settings
        try:
            async with self._connect(self.url) as ws:
                h = self.health
                h.connected, h.last_message_at = True, self._clock()
                h.connections += 1
                self._seq.reset()
                connected_at = self._clock()
                log_event(self._log, 20, "ws_connected", route=self.route, streams=len(self.streams))
                poll = min(s.ws_stale_after_s, 1.0)
                while not stop.is_set():
                    if self._clock() - connected_at > s.ws_planned_reconnect_s:
                        h.planned_reconnects += 1
                        return "planned"
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=poll)
                    except asyncio.TimeoutError:
                        if self._clock() - h.last_message_at > s.ws_stale_after_s:
                            h.stale_reconnects += 1
                            return "stale"
                        continue
                    h.last_message_at = self._clock()
                    h.messages += 1
                    if not self._ingest(raw):
                        h.overflow_reconnects += 1
                        return "overflow"
                return "stopped"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - cualquier fallo de conexión implica reconexión controlada
            self.health.last_error = f"{type(e).__name__}: {e}"
            log_event(self._log, 30, "ws_connection_lost", error=self.health.last_error)
            return "disconnected"

    def _ingest(self, raw: Any) -> bool:
        """Devuelve False si hubo desbordamiento de cola (hay que reiniciar la conexión)."""
        h = self.health
        try:
            ev = decode_message(raw)
        except DataValidationError as e:
            h.parse_errors += 1
            log_event(self._log, 30, "ws_parse_error", error=str(e))
            return True
        ts = getattr(ev, "event_time_ms", None)
        if ts:
            h.last_latency_ms = float(self._now_ms() - ts)
        if isinstance(ev, AggTradeEvent):
            verdict = self._seq.check(ev.trade.symbol, ev.trade.agg_id)
            if verdict == "duplicate":
                h.duplicates += 1
                return True
            if verdict == "out_of_order":
                h.out_of_order += 1
                return True
            if verdict == "gap":
                h.seq_gaps += 1
                h.gap_symbols.add(ev.trade.symbol)
        try:
            self._queue.put_nowait(ev)
        except asyncio.QueueFull:
            log_event(self._log, 40, "ws_queue_overflow", size=self._queue.qsize())
            while not self._queue.empty():
                self._queue.get_nowait()
            return False
        return True

    def _emit(self, ev: Event) -> None:
        """Eventos de control (StreamReset) tienen prioridad sobre datos pendientes que ya no son fiables."""
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(ev)

    async def _consume(self, stop: asyncio.Event) -> None:
        while True:
            ev = await self._queue.get()
            try:
                res = self._on_event(ev)
                if inspect.isawaitable(res):
                    await res
            except Exception as e:  # noqa: BLE001 - un handler defectuoso no debe tumbar la conexión
                log_event(self._log, 40, "ws_handler_error", error=f"{type(e).__name__}: {e}")
