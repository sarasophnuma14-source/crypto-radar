import asyncio
import json
import unittest
from decimal import Decimal as D

from market_radar.connectors.binance.errors import TransportError
from market_radar.connectors.binance.streams import KlineEvent, StreamReset
from market_radar.config import Settings
from market_radar.connectors.binance.ws_client import MarketStream
from market_radar.domain.models import BookTicker, Instrument, Ticker24h, Universe
from market_radar.execution.guard import Environment
from market_radar.paper.sim_exchange import SimExchange
from market_radar.persistence import AuditStore
from market_radar.runtime.bot import Ema20Bot, shard
from market_radar.runtime.feed import CandleFeed
from market_radar.runtime.universe import UniverseParams, select_universe
from market_radar.strategies.ema20_retest import Ema20Params, Ema20RetestStrategy

from .ema20_fixtures import S, long_signal_candles, mk
from .test_ws_client import FakeConnect, nosleep

P = Ema20Params(min_slope_per_bar=0.0)


def inst(sym, **kw):
    d = dict(symbol=sym, pair=sym, contract_type="PERPETUAL", status="TRADING", base_asset=sym[:-4], quote_asset="USDT",
             margin_asset="USDT", price_precision=2, quantity_precision=3, tick_size=D("0.1"), step_size=D("0.001"),
             min_qty=D("0.001"), max_qty=D("1000"), min_notional=D("5"), onboard_ts_ms=None, delivery_ts_ms=None,
             underlying_type=None, universe=Universe.CRYPTO_PERP)
    d.update(kw)
    return Instrument(**d)


def tick(sym, qv=5e7):
    return Ticker24h(sym, 0, 1, 1, qv, 1, 0, 0)


def book(sym, bid=100.0, ask=100.01):
    return BookTicker(sym, 1, bid, 1, ask, 1, 1)


class UniverseTests(unittest.TestCase):
    def test_filters(self):
        insts = [inst("AUSDT"), inst("BUSDT", quote_asset="BUSD"), inst("CUSDT", contract_type="CURRENT_QUARTER"),
                 inst("DUSDT", status="BREAK"), inst("EUSDT", tick_size=None), inst("FUSDT"), inst("GUSDT"), inst("HUSDT")]
        ticks = [tick(s.symbol) for s in insts]
        ticks[5] = tick("FUSDT", 1.0)
        books = [book(s.symbol) for s in insts]
        books[6] = book("GUSDT", 100.0, 101.0)
        books.pop()        # HUSDT sin libro
        r = select_universe(insts, ticks, books, UniverseParams())
        self.assertEqual(r.symbols, ["AUSDT"])
        self.assertEqual(r.excluded["BUSDT"], "NOT_USDT"); self.assertEqual(r.excluded["CUSDT"], "NOT_PERPETUAL")
        self.assertEqual(r.excluded["DUSDT"], "STATUS_BREAK"); self.assertEqual(r.excluded["EUSDT"], "INCOMPLETE_RULES")
        self.assertEqual(r.excluded["FUSDT"], "LOW_VOLUME"); self.assertEqual(r.excluded["GUSDT"], "WIDE_SPREAD")
        self.assertEqual(r.excluded["HUSDT"], "NO_VALID_BOOK")

    def test_universe_update_between_refreshes(self):
        def run(insts):
            return select_universe(insts, [tick(i.symbol) for i in insts], [book(i.symbol) for i in insts])
        before = run([inst("AUSDT"), inst("BUSDT")])
        after = run([inst("AUSDT", status="BREAK"), inst("BUSDT", tick_size=D("0.01")), inst("CUSDT")])   # A suspendido, C nuevo
        self.assertEqual(before.symbols and sorted(before.symbols), ["AUSDT", "BUSDT"])
        self.assertEqual(sorted(after.symbols), ["BUSDT", "CUSDT"])
        self.assertEqual(after.excluded["AUSDT"], "STATUS_BREAK")

    def test_no_silent_top20_cap(self):
        insts = [inst(f"C{i:03d}USDT") for i in range(300)]
        r = select_universe(insts, [tick(i.symbol) for i in insts], [book(i.symbol) for i in insts])
        self.assertEqual(len(r.symbols), 300)

    def test_explicit_cap_is_reported(self):
        insts = [inst(f"C{i:03d}USDT") for i in range(10)]
        r = select_universe(insts, [tick(i.symbol) for i in insts], [book(i.symbol) for i in insts], UniverseParams(max_symbols=4))
        self.assertEqual(r.reason_counts["CAP_MAX_SYMBOLS"], 6)


class FeedTests(unittest.TestCase):
    def make(self, history=None, fail=False):
        self.signals = []
        self.fetches = 0
        self.history = history or []
        self.now = 10 ** 15

        def fetch(sym, limit):
            self.fetches += 1
            if fail:
                raise TransportError("down")
            return list(self.history)
        st = Ema20RetestStrategy(P)
        self.feed = CandleFeed(st, fetch, self.signals.append, lambda: self.now)
        self.feed.set_symbols(["BTCUSDT"]); self.feed.needs_resync.clear()
        return self.feed

    def run_series(self, cs):
        for c in cs:
            self.now = c.close_time_ms + 1000
            self.feed.on_candle(c)

    def test_signal_emitted_once_and_duplicates_ignored(self):
        self.make(); cs = long_signal_candles()
        self.run_series(cs)
        self.run_series([cs[-1], cs[-1]])           # el WS repite el mensaje de cierre
        self.assertEqual(len(self.signals), 1)

    def test_open_candle_never_trades(self):
        self.make(); cs = long_signal_candles()
        self.run_series(cs[:-1])
        from dataclasses import replace
        self.run_series([replace(cs[-1], closed=False)])
        self.assertEqual(self.signals, [])
        self.assertEqual(self.feed.stats["closed"], len(cs) - 1)

    def test_untracked_symbol_ignored(self):
        self.make(); self.feed.on_candle(mk(0, 1, 1, 1, 1, sym="ETHUSDT"))
        self.assertEqual(self.feed.stats["closed"], 0)

    def test_gap_triggers_rest_recovery_and_same_signal_id(self):
        cs = long_signal_candles()
        self.make(history=cs)
        self.run_series(cs[:70])
        self.now = cs[-1].close_time_ms + 1000
        self.feed.on_candle(cs[-1])                  # llegan velas con hueco: 70..(n-2) perdidas
        self.assertGreaterEqual(self.fetches, 1)
        self.assertEqual(len(self.signals), 1)
        self.assertEqual(self.signals[0].signal_id, "BTCUSDT:LONG:%d" % (65 * S))

    def test_stream_reset_forces_resync_and_replay_is_idempotent_by_id(self):
        cs = long_signal_candles()
        self.make(history=cs)
        self.run_series(cs)
        first = self.signals[0].signal_id
        self.feed.on_event(StreamReset("disconnected"))
        self.assertIn("BTCUSDT", self.feed.needs_resync)
        self.now = cs[-1].close_time_ms + 1000
        self.assertEqual(self.feed.resync_pending(), 1)
        self.assertEqual({s.signal_id for s in self.signals}, {first})      # engine ya la consumió: no se re-emite

    def test_fresh_engine_after_restart_reemits_same_id_for_store_dedup(self):
        cs = long_signal_candles()
        self.make(history=cs)
        self.now = cs[-1].close_time_ms + 1000
        self.feed.resync("BTCUSDT")
        self.assertEqual([s.signal_id for s in self.signals], ["BTCUSDT:LONG:%d" % (65 * S)])

    def test_resync_failure_keeps_pending_and_blocks_health(self):
        self.make(fail=True); self.feed.needs_resync.add("BTCUSDT")
        self.assertFalse(self.feed.resync("BTCUSDT"))
        self.assertIn("BTCUSDT", self.feed.needs_resync)
        self.assertFalse(self.feed.healthy)

    def test_stale_detection(self):
        self.make(); cs = long_signal_candles()
        self.run_series(cs)
        self.now = cs[-1].close_time_ms + 1000
        self.assertEqual(self.feed.stale_symbols(), [])
        self.now = cs[-1].close_time_ms + 10 * S
        self.assertEqual(self.feed.stale_symbols(), ["BTCUSDT"])

    def test_memory_is_bounded(self):
        self.make(); n = 1500
        from market_radar.tests.ema20_fixtures import from_closes
        self.run_series(from_closes([100 + (i % 7) * 0.1 for i in range(n)]))
        e = self.feed.strategy.engine("BTCUSDT")
        self.assertLessEqual(len(e._candles), P.history)
        self.assertLessEqual(len(e._ema), P.history)


class BotTests(unittest.TestCase):
    def test_shards_not_threads_per_contract(self):
        names = [f"s{i}" for i in range(500)]
        self.assertEqual([len(x) for x in shard(names, 200)], [200, 200, 100])

    def test_websocket_reconnect_resyncs_and_no_duplicate_orders(self):
        cs = long_signal_candles()

        def msg(c, closed=True):
            return json.dumps({"stream": "btcusdt@kline_3m", "data": {"e": "kline", "E": c.close_time_ms, "s": c.symbol, "k": {
                "s": c.symbol, "i": "3m", "t": c.open_time_ms, "T": c.close_time_ms, "o": str(c.open), "h": str(c.high),
                "l": str(c.low), "c": str(c.close), "v": "10", "q": "1000", "n": 5, "V": "5", "Q": "500", "x": closed}}})

        class Rest:
            def __init__(self): self.n = 0
            def klines(self, s, i, limit=500): self.n += 1; return list(cs)
            def exchange_info(self):
                from market_radar.domain.models import ExchangeInfo
                return ExchangeInfo(1, (), (inst("BTCUSDT"),))
            def ticker_24h(self): return [tick("BTCUSDT")]
            def book_ticker(self, symbol=None): return [book("BTCUSDT", 118.40, 118.41)]

        ex = SimExchange(10_000.0, start_ms=cs[-1].close_time_ms)
        ex.set_price("BTCUSDT", 118.4)
        store = AuditStore()
        clock = {"t": cs[-1].close_time_ms + 1000}
        rest = Rest()
        conn = FakeConnect([[msg(c) for c in cs[:70]] + [ConnectionError("drop")],     # sesión 1: se corta antes de la confirmación
                            [msg(cs[-1])] + ["HANG"]])                                  # sesión 2: tras reconectar llega la confirmación

        def factory(streams, handler, settings):
            return MarketStream(streams, handler, settings, connect=conn, sleep=nosleep, now_ms=lambda: clock["t"])
        bot = Ema20Bot(rest, ex, store, Settings(ws_stale_after_s=60), P, None, UniverseParams(), factory,
                       now_ms=lambda: clock["t"], monitor_every_s=0.01)

        async def go():
            stop = asyncio.Event()
            t = asyncio.create_task(bot.run(stop))
            for _ in range(300):
                await asyncio.sleep(0.02)
                if ex.get_positions():
                    break
            stop.set()
            await asyncio.wait_for(t, 5)
        asyncio.run(go())
        self.assertEqual(len([f for f in ex.fills if f.side == "BUY"]), 1)
        self.assertEqual(len(ex.get_positions()), 1)
        self.assertGreaterEqual(bot.feed.stats["resets"], 1)
        self.assertEqual(bot.adapter.environment, Environment.PAPER)


if __name__ == "__main__":
    unittest.main()
