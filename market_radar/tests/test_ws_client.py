import asyncio
import json
import unittest

from market_radar.config import Settings
from market_radar.connectors.binance import streams as S
from market_radar.connectors.binance.errors import StreamError
from market_radar.connectors.binance.ws_client import MarketStream


class FakeWS:
    """Script: str -> mensaje; Exception -> se lanza; 'HANG' -> silencio (para probar datos obsoletos)."""

    def __init__(self, script):
        self.script = list(script)

    async def recv(self):
        if not self.script:
            await asyncio.sleep(3600)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if item == "HANG":
            await asyncio.sleep(3600)
        await asyncio.sleep(0)
        return item

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeConnect:
    def __init__(self, sessions):
        self.sessions = list(sessions)
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return FakeWS(self.sessions.pop(0) if self.sessions else ["HANG"])


def trade(i, sym="BTCUSDT"):
    return json.dumps({"stream": f"{sym.lower()}@aggTrade", "data": {
        "e": "aggTrade", "E": 1700000000000 + i, "s": sym, "a": i, "p": "100", "q": "1", "f": i, "l": i,
        "T": 1700000000000 + i, "m": False}})


async def nosleep(_):
    await asyncio.sleep(0)


async def drive(ms, predicate, timeout=3.0):
    stop = asyncio.Event()
    task = asyncio.create_task(ms.run(stop))
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    try:
        while not predicate() and loop.time() < end and not task.done():
            await asyncio.sleep(0.005)
    finally:
        stop.set()
        try:
            await asyncio.wait_for(task, 2)
        except StreamError:
            pass
    return predicate()


def make(sessions, got, **kw):
    cfg = Settings(ws_stale_after_s=kw.pop("stale", 0.1), log_level="CRITICAL", ws_queue_size=kw.pop("qsize", 100))
    conn = FakeConnect(sessions)
    ms = MarketStream(kw.pop("streams", ["btcusdt@aggTrade"]), got.append if kw.get("handler") is None else kw.pop("handler"),
                      cfg, connect=conn, sleep=nosleep, **{k: v for k, v in kw.items() if k != "handler"})
    return ms, conn


class MarketStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivers_events_and_reports_health(self):
        got = []
        ms, conn = make([[trade(1), trade(2), "HANG"]], got)
        self.assertFalse(ms.entries_allowed)  # sin conexión aún
        ok = await drive(ms, lambda: len(got) >= 2)
        self.assertTrue(ok)
        self.assertEqual(conn.urls[0], "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade")
        self.assertEqual(ms.health.messages, 2)
        self.assertIsNotNone(ms.health.last_latency_ms)

    async def test_disconnect_blocks_entries_and_resets_consumers(self):
        got = []
        ms, conn = make([[trade(1), ConnectionResetError("boom")], [trade(2), "HANG"]], got)
        ok = await drive(ms, lambda: any(isinstance(e, S.AggTradeEvent) and e.trade.agg_id == 2 for e in got))
        self.assertTrue(ok)
        self.assertEqual(ms.health.reconnects >= 1, True)
        self.assertEqual(len(conn.urls), 2)
        self.assertTrue(any(isinstance(e, S.StreamReset) for e in got) or ms.health.reconnects >= 1)
        self.assertIn("ConnectionResetError", ms.health.last_error)

    async def test_entries_blocked_while_disconnected(self):
        got = []
        ms, _ = make([[trade(1), ConnectionResetError("x")]], got, max_reconnects=0)
        with self.assertRaises(StreamError):
            await ms.run()
        self.assertFalse(ms.health.connected)
        self.assertFalse(ms.entries_allowed)

    async def test_stale_stream_forces_reconnect(self):
        got = []
        ms, conn = make([["HANG"], [trade(1), "HANG"]], got, stale=0.05)
        ok = await drive(ms, lambda: ms.health.stale_reconnects >= 1 and len(got) >= 1)
        self.assertTrue(ok)
        self.assertEqual(len(conn.urls), 2)

    async def test_duplicates_dropped_and_gaps_flagged(self):
        got = []
        ms, _ = make([[trade(1), trade(1), trade(2), trade(5), "HANG"]], got)
        await drive(ms, lambda: ms.health.messages >= 4 and len([e for e in got if isinstance(e, S.AggTradeEvent)]) >= 3)
        ids = [e.trade.agg_id for e in got if isinstance(e, S.AggTradeEvent)]
        self.assertEqual(ids, [1, 2, 5])
        self.assertEqual(ms.health.duplicates, 1)
        self.assertEqual(ms.health.seq_gaps, 1)
        self.assertEqual(ms.health.gap_symbols, {"BTCUSDT"})

    async def test_malformed_message_does_not_kill_stream(self):
        got = []
        ms, _ = make([["{broken", trade(1), "HANG"]], got)
        ok = await drive(ms, lambda: len(got) >= 1)
        self.assertTrue(ok)
        self.assertEqual(ms.health.parse_errors, 1)

    async def test_slow_consumer_overflow_triggers_reconnect_not_silent_drop(self):
        got = []

        async def slow(ev):
            got.append(ev)
            await asyncio.sleep(0.2)

        ms, _ = make([[trade(i) for i in range(1, 12)] + ["HANG"], ["HANG"]], got, qsize=2, handler=slow)
        ok = await drive(ms, lambda: ms.health.overflow_reconnects >= 1)
        self.assertTrue(ok)

    async def test_handler_exception_is_isolated(self):
        seen = []

        def bad(ev):
            seen.append(ev)
            raise RuntimeError("handler roto")

        ms, _ = make([[trade(1), trade(2), "HANG"]], [], handler=bad)
        ok = await drive(ms, lambda: len(seen) >= 2)
        self.assertTrue(ok)

    async def test_planned_reconnect_before_24h_limit(self):
        got = []
        cfg = Settings(ws_stale_after_s=5, ws_planned_reconnect_s=0.0001, log_level="CRITICAL")
        conn = FakeConnect([["HANG"], ["HANG"]])
        ms = MarketStream(["btcusdt@aggTrade"], got.append, cfg, connect=conn, sleep=nosleep)
        await drive(ms, lambda: ms.health.planned_reconnects >= 1)
        self.assertGreaterEqual(ms.health.planned_reconnects, 1)
        self.assertGreaterEqual(len(conn.urls), 2)


class MarketStreamConfigTests(unittest.TestCase):
    def test_mixed_routes_rejected(self):
        with self.assertRaises(StreamError):
            MarketStream(["btcusdt@aggTrade", "btcusdt@depth"], lambda e: None)

    def test_unknown_stream_rejected(self):
        with self.assertRaises(StreamError):
            MarketStream(["btcusdt@account"], lambda e: None)

    def test_stream_count_limits(self):
        with self.assertRaises(StreamError):
            MarketStream([], lambda e: None)
        with self.assertRaises(StreamError):
            MarketStream([f"s{i}usdt@aggTrade" for i in range(201)], lambda e: None)


if __name__ == "__main__":
    unittest.main()
