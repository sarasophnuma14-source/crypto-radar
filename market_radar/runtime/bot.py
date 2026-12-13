"""Bot EMA20 Retest. Un único bucle asyncio: los streams se agrupan en fragmentos (<= ws_max_streams por conexión),
las llamadas bloqueantes (REST/órdenes) se serializan en UN hilo de trabajo (nunca un hilo por contrato).

La ejecución real está bloqueada: el único `ExchangeAdapter` admitido es PAPER (SimExchange) o TESTNET; ambos pasan
por `execution.guard.assert_order_allowed`.
"""
from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, Optional

from ..config import Settings
from ..connectors.binance.errors import ConnectorError
from ..connectors.binance.streams import KlineEvent, kline_stream
from ..connectors.binance.ws_client import MarketStream
from ..data.instruments import InstrumentRegistry
from ..execution.adapter import ExchangeAdapter
from ..execution.order_manager import OrderManager
from ..execution.reconciler import Reconciler
from ..logging_utils import get_logger, log_event
from ..persistence.store import AuditStore
from ..risk.manager import RiskManager, RiskParams
from ..strategies.ema20_retest import Ema20Params, Ema20RetestStrategy, Signal, StrategyEvent
from .feed import CandleFeed
from .universe import UniverseParams, UniverseResult, select_universe

StreamFactory = Callable[..., MarketStream]


def shard(streams: List[str], size: int) -> List[List[str]]:
    return [streams[i:i + size] for i in range(0, len(streams), size)]


class Ema20Bot:
    def __init__(self, rest, adapter: ExchangeAdapter, store: AuditStore, settings: Optional[Settings] = None,
                 strategy_params: Optional[Ema20Params] = None, risk_params: Optional[RiskParams] = None,
                 universe_params: Optional[UniverseParams] = None, stream_factory: StreamFactory = MarketStream,
                 now_ms: Callable[[], int] = lambda: int(time.time() * 1000), universe_refresh_s: float = 3600.0,
                 monitor_every_s: float = 30.0):
        self.settings = settings or Settings()
        self.rest, self.store, self.adapter = rest, store, adapter
        self.sp = strategy_params or Ema20Params()
        self.up = universe_params or UniverseParams()
        self.registry = InstrumentRegistry()
        self.risk = RiskManager(risk_params)
        self._now, self._factory = now_ms, stream_factory
        self.universe_refresh_s, self.monitor_every_s = universe_refresh_s, monitor_every_s
        self.universe = UniverseResult([])
        self.strategy = Ema20RetestStrategy(self.sp, self._on_strategy_event)
        self.feed = CandleFeed(self.strategy, self._fetch_klines, self._on_signal, now_ms)
        self.om = OrderManager(adapter, store, self.risk, self.registry.get, self._entries_allowed, now_ms)
        self.reconciler = Reconciler(adapter, store, self.om)
        self.streams: List[MarketStream] = []
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mr-worker")   # concurrencia acotada
        self._lock = asyncio.Lock()
        self._log = get_logger("runtime.bot")

    def _entries_allowed(self) -> bool:
        return self.feed.healthy and all(s.entries_allowed for s in self.streams)

    # ---- callbacks síncronos (se ejecutan en el hilo de trabajo) ----
    def _fetch_klines(self, symbol: str, limit: int):
        return self.rest.klines(symbol, self.sp.interval, limit=min(limit, 1500))

    def _on_strategy_event(self, ev: StrategyEvent) -> None:
        if ev.kind in ("BREAKOUT", "CONFIRMED", "INVALIDATED", "EXPIRED", "STALE_SIGNAL", "DATA_GAP", "WEAK_SLOPE"):
            self.store.append("STRATEGY_" + ev.kind, symbol=ev.symbol, candle_open_ms=ev.time_ms, detail=ev.detail)

    def _on_signal(self, sig: Signal) -> None:
        try:
            quote = self.rest.book_ticker(sig.symbol)[0]
            ref = quote.ask if sig.direction == "LONG" else quote.bid      # siguiente precio disponible
        except (ConnectorError, IndexError) as e:
            self.store.append("SIGNAL_DROPPED", symbol=sig.symbol, signal_id=sig.signal_id, reason=f"sin precio: {e}")
            return
        res = self.om.submit(sig, ref)
        log_event(self._log, 20, "signal_processed", signal=sig.signal_id, status=res.status, reason=res.reason)

    # ---- universo ----
    def refresh_universe(self) -> UniverseResult:
        info = self.rest.exchange_info()
        changes = self.registry.update(info.instruments)
        res = select_universe(self.registry.all(), self.rest.ticker_24h(), self.rest.book_ticker(), self.up)
        self.store.append("UNIVERSE_REFRESH", size=len(res.symbols), exclusions=res.reason_counts,
                          rule_changes=[(c.symbol, c.kind) for c in changes if c.kind != "ADDED"][:50])
        self.universe = res
        self.feed.set_symbols(res.symbols)
        return res

    # ---- asyncio ----
    async def _blocking(self, fn, *a):
        async with self._lock:
            return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *a)

    async def _handle(self, ev) -> None:
        if isinstance(ev, KlineEvent) and not ev.candle.closed:
            if ev.candle.symbol in self.feed.tracked:
                self.feed.last_price[ev.candle.symbol] = ev.candle.close
            return                                       # velas en formación: solo precio, jamás señales
        await self._blocking(self.feed.on_event, ev)

    def _build_streams(self) -> List[MarketStream]:
        names = [kline_stream(s, self.sp.interval) for s in self.universe.symbols]
        return [self._factory(chunk, self._handle, self.settings) for chunk in shard(names, self.settings.ws_max_streams)]

    async def _monitor(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._blocking(self.feed.resync_pending, 20)
                await self._blocking(self.om.sync_closed)
                log_event(self._log, 20, "health", **self.feed.health(), streams=[s.health.connected for s in self.streams])
            except ConnectorError as e:
                log_event(self._log, 40, "monitor_error", error=str(e))
            try:
                await asyncio.wait_for(stop.wait(), self.monitor_every_s)
            except asyncio.TimeoutError:
                pass

    async def run(self, stop: Optional[asyncio.Event] = None) -> None:
        stop = stop or asyncio.Event()
        await self._blocking(self.reconciler.reconcile)          # recuperar estado antes de operar
        while not stop.is_set():
            await self._blocking(self.refresh_universe)
            round_stop = asyncio.Event()
            self.streams = self._build_streams()
            tasks = [asyncio.create_task(s.run(round_stop)) for s in self.streams]
            tasks.append(asyncio.create_task(self._monitor(round_stop)))
            try:
                await asyncio.wait_for(stop.wait(), self.universe_refresh_s)
            except asyncio.TimeoutError:
                pass
            round_stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._pool.shutdown(wait=False)
