"""Standalone read-only EMA20 indicator agent (no order-capable dependencies)."""
from __future__ import annotations

import argparse
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

from ..alerts.indicator import IndicatorAlertService, telegram_notifier
from ..config import Settings, load_settings
from ..connectors.binance.rest import BinanceUSDMPublicClient
from ..connectors.binance.streams import KlineEvent, kline_stream
from ..connectors.binance.ws_client import MarketStream
from ..persistence.store import AuditStore
from ..strategies.ema20_retest import Ema20Params, Ema20RetestStrategy, Signal, StrategyEvent
from .feed import CandleFeed
from .universe import UniverseParams, select_universe


class ReadOnlyIndicatorAgent:
    """Market-data -> existing EMA20 strategy -> deduplicated alert. No execution adapter exists here."""

    def __init__(self, rest=None, store=None, settings: Optional[Settings] = None,
                 strategy_params: Optional[Ema20Params] = None, universe_params: Optional[UniverseParams] = None,
                 stream_factory=MarketStream, now_ms=lambda: int(time.time() * 1000),
                 universe_refresh_s: float = 3600.0, notifier=None):
        self.settings = settings or load_settings()
        self.rest = rest or BinanceUSDMPublicClient(self.settings)
        self.store = store or AuditStore("ema20_indicator_agent.sqlite3")
        self.strategy_params = strategy_params or Ema20Params()
        self.universe_params = universe_params or UniverseParams()
        self._factory, self._now = stream_factory, now_ms
        self.universe_refresh_s = universe_refresh_s
        self.strategy = Ema20RetestStrategy(self.strategy_params, self._on_strategy_event)
        self.alerts = IndicatorAlertService(self.store, notifier, self.strategy_params.rr)
        self.feed = CandleFeed(self.strategy, self._fetch_klines, self._on_signal, now_ms)
        self.streams: List[MarketStream] = []
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ema20-alert-readonly")
        self._lock = asyncio.Lock()

    def _fetch_klines(self, symbol, limit):
        return self.rest.klines(symbol, self.strategy_params.interval, limit=min(limit, 1500))

    def _on_strategy_event(self, event: StrategyEvent):
        self.store.append("INDICATOR_STRATEGY_" + event.kind, symbol=event.symbol,
                          candle_open_ms=event.time_ms, detail=event.detail, mode="ALERT_ONLY")

    def _on_signal(self, signal: Signal):
        # Public book ticker only; no signed requests and no execution calls.
        quotes = self.rest.book_ticker(signal.symbol)
        if not quotes:
            self.store.append("INDICATOR_ALERT_DROPPED", symbol=signal.symbol,
                              signal_id=signal.signal_id, reason="PUBLIC_BOOK_TICKER_UNAVAILABLE")
            return
        quote = quotes[0]
        reference = quote.ask if signal.direction == "LONG" else quote.bid
        alert = self.alerts.publish(signal, reference)
        if alert:
            print(f"ALERT {alert.direction} {alert.symbol} entry={alert.entry_reference:g} "
                  f"SL={alert.stop:g} TP={alert.target:g} id={alert.signal_id}", flush=True)

    def refresh_universe(self):
        info = self.rest.exchange_info()
        result = select_universe(info.instruments,
                                 self.rest.ticker_24h(), self.rest.book_ticker(), self.universe_params)
        self.feed.set_symbols(result.symbols)
        self.store.append("INDICATOR_UNIVERSE_REFRESH", eligible=len(result.symbols),
                          excluded=len(result.excluded), reason_counts=result.reason_counts,
                          mode="ALERT_ONLY")
        return result

    async def _blocking(self, fn, *args):
        async with self._lock:
            return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    async def _handle(self, event):
        if isinstance(event, KlineEvent) and not event.candle.closed:
            if event.candle.symbol in self.feed.tracked:
                self.feed.last_price[event.candle.symbol] = event.candle.close
            return
        await self._blocking(self.feed.on_event, event)

    def _build_streams(self):
        names = [kline_stream(symbol, self.strategy_params.interval) for symbol in sorted(self.feed.tracked)]
        return [self._factory(names[i:i + self.settings.ws_max_streams], self._handle, self.settings)
                for i in range(0, len(names), self.settings.ws_max_streams)]

    async def run(self, stop: Optional[asyncio.Event] = None):
        stop = stop or asyncio.Event()
        try:
            while not stop.is_set():
                await self._blocking(self.refresh_universe)
                await self._blocking(self.feed.resync_pending, 20)
                self.streams = self._build_streams()
                if not self.streams:
                    await asyncio.sleep(30)
                    continue
                round_stop = asyncio.Event()
                tasks = [asyncio.create_task(stream.run(round_stop)) for stream in self.streams]
                try:
                    refresh_deadline = asyncio.get_running_loop().time() + self.universe_refresh_s
                    while not stop.is_set():
                        delivered = await self._blocking(self.alerts.retry_pending)
                        if delivered:
                            print(f"RETRIED_ALERTS {delivered}", flush=True)
                        remaining = refresh_deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            break
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=min(10.0, remaining))
                        except asyncio.TimeoutError:
                            continue
                except asyncio.CancelledError:
                    raise
                round_stop.set()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._pool.shutdown(wait=False)

    def close(self):
        self.store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="ema20_indicator_agent.sqlite3")
    parser.add_argument("--telegram", action="store_true", help="habilita alertas Telegram mediante variables de entorno")
    args = parser.parse_args(argv)
    settings = load_settings()
    store = AuditStore(args.db)
    notifier = telegram_notifier() if args.telegram else None
    agent = ReadOnlyIndicatorAgent(settings=settings, store=store, notifier=notifier)
    try:
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass
    finally:
        agent.close()


if __name__ == "__main__":
    main()
