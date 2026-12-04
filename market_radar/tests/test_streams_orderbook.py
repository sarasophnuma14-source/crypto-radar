import unittest

from market_radar.connectors.binance import parsers as P
from market_radar.connectors.binance import streams as S
from market_radar.connectors.binance.errors import OrderBookDesync, StreamError
from market_radar.connectors.binance.orderbook import BookState, LocalOrderBook
from market_radar.domain.models import BookLevel, DataValidationError, OrderBookSnapshot

from .helpers import fixture


def lv(*pairs):
    return tuple(BookLevel(p, q) for p, q in pairs)


def snap(last_id=1000):
    return OrderBookSnapshot("BTCUSDT", last_id, None, lv((99.9, 5), (99.8, 3)), lv((100.1, 4), (100.2, 6)))


def ev(U, u, pu, bids=(), asks=()):
    return S.DepthUpdateEvent("BTCUSDT", 1, U, u, pu, lv(*bids), lv(*asks))


class StreamRoutingTests(unittest.TestCase):
    def test_routes(self):
        self.assertEqual(S.route_for("btcusdt@bookTicker"), "public")
        self.assertEqual(S.route_for("btcusdt@depth@100ms"), "public")
        self.assertEqual(S.route_for("btcusdt@depth20@500ms"), "public")
        self.assertEqual(S.route_for("btcusdt@aggTrade"), "market")
        self.assertEqual(S.route_for("btcusdt@kline_1m"), "market")
        self.assertEqual(S.route_for("btcusdt@markPrice@1s"), "market")

    def test_unknown_and_private_streams_rejected(self):
        for bad in ("btcusdt@kline_7m", "abc123listenKey", "btcusdt@account", "btcusdt@ORDER_TRADE_UPDATE", ""):
            with self.assertRaises(StreamError):
                S.route_for(bad)

    def test_build_url(self):
        u = S.build_url("wss://fstream.binance.com", "market", ["btcusdt@aggTrade", "ethusdt@markPrice"])
        self.assertEqual(u, "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/ethusdt@markPrice")
        with self.assertRaises(StreamError):
            S.build_url("wss://fstream.binance.com", "private", ["btcusdt@aggTrade"])
        with self.assertRaises(StreamError):
            S.build_url("wss://fstream.binance.com", "public", ["btcusdt@aggTrade"])

    def test_split_by_route(self):
        r = S.split_by_route(["a@aggTrade", "a@depth", "b@bookTicker"])
        self.assertEqual(r, {"market": ["a@aggTrade"], "public": ["a@depth", "b@bookTicker"]})


class DecodeTests(unittest.TestCase):
    def test_kline(self):
        e = S.decode_message(fixture("ws_kline.json"))
        self.assertIsInstance(e, S.KlineEvent)
        self.assertTrue(e.candle.closed)
        self.assertEqual(e.candle.close, 101.0)

    def test_depth(self):
        e = S.decode_message(__import__("json").dumps(fixture("ws_depth.json")))
        self.assertEqual((e.first_id, e.final_id, e.prev_final_id), (1001, 1003, 1000))

    def test_agg_trade_mark_book(self):
        a = S.decode_message({"e": "aggTrade", "E": 5, "s": "BTCUSDT", "a": 7, "p": "1.5", "q": "2", "f": 1, "l": 2, "T": 5, "m": False})
        self.assertEqual(a.trade.agg_id, 7)
        m = S.decode_message({"e": "markPriceUpdate", "E": 5, "s": "BTCUSDT", "p": "10", "i": "9.9", "r": "0.0001", "T": 9})
        self.assertEqual(m.mark.index_price, 9.9)
        b = S.decode_message({"e": "bookTicker", "u": 3, "s": "BTCUSDT", "b": "9", "B": "1", "a": "10", "A": "2", "T": 5, "E": 5})
        self.assertEqual(b.ticker.ask, 10.0)

    def test_unknown_and_malformed(self):
        self.assertIsInstance(S.decode_message({"e": "somethingNew"}), S.UnknownEvent)
        with self.assertRaises(DataValidationError):
            S.decode_message("{not json")
        with self.assertRaises(DataValidationError):
            S.decode_message({"e": "aggTrade", "s": "X"})

    def test_sequence_tracker(self):
        t = S.SequenceTracker()
        self.assertEqual([t.check("X", i) for i in (5, 6, 6, 4, 9, 10)],
                         ["ok", "ok", "duplicate", "out_of_order", "gap", "ok"])


class LocalOrderBookTests(unittest.TestCase):
    def test_official_sync_sequence(self):
        b = LocalOrderBook("BTCUSDT")
        b.on_event(ev(990, 995, 989, bids=[(50, 1)]))  # anterior al snapshot: se descarta
        b.on_event(ev(1000, 1003, 999, bids=[(99.9, 7)], asks=[(100.1, 0)]))
        b.apply_snapshot(snap(1000))
        self.assertTrue(b.usable)
        self.assertEqual(b.best_bid(), (99.9, 7))
        self.assertEqual(b.best_ask(), (100.2, 6))  # 100.1 eliminado por qty 0
        self.assertNotIn(50, dict(b.top()[0]))

    def test_first_event_must_straddle_snapshot(self):
        b = LocalOrderBook("BTCUSDT")
        b.on_event(ev(1005, 1006, 1004))  # snapshot demasiado viejo: U > lastUpdateId
        with self.assertRaises(OrderBookDesync):
            b.apply_snapshot(snap(1000))
        self.assertEqual(b.state, BookState.DESYNCED)

    def test_event_covering_snapshot_applied_after_sync(self):
        b = LocalOrderBook("BTCUSDT")
        b.apply_snapshot(snap(1000))
        b.on_event(ev(998, 1002, 997, bids=[(99.9, 9)]))  # U <= L <= u
        b.on_event(ev(1003, 1004, 1002, bids=[(99.8, 0)]))
        self.assertEqual(b.top()[0], [(99.9, 9)])

    def test_gap_detected(self):
        b = LocalOrderBook("BTCUSDT")
        b.apply_snapshot(snap(1000))
        b.on_event(ev(1000, 1003, 999))
        with self.assertRaises(OrderBookDesync):
            b.on_event(ev(1005, 1006, 1004))  # pu != u previo: se perdió un mensaje
        self.assertFalse(b.usable)
        with self.assertRaises(OrderBookDesync):  # no se aceptan más eventos hasta un nuevo snapshot
            b.on_event(ev(1007, 1008, 1006))

    def test_recover_after_desync(self):
        b = LocalOrderBook("BTCUSDT")
        b.apply_snapshot(snap(1000))
        b.on_event(ev(1000, 1003, 999))
        with self.assertRaises(OrderBookDesync):
            b.on_event(ev(1010, 1011, 1009))
        b.reset()
        b.apply_snapshot(snap(1011))
        b.on_event(ev(1011, 1013, 1010, bids=[(99.0, 1)]))
        self.assertTrue(b.usable)

    def test_duplicate_event_is_a_desync_not_silently_applied(self):
        b = LocalOrderBook("BTCUSDT")
        b.apply_snapshot(snap(1000))
        e = ev(1000, 1003, 999)
        b.on_event(e)
        with self.assertRaises(OrderBookDesync):
            b.on_event(e)

    def test_crossed_book_desyncs(self):
        b = LocalOrderBook("BTCUSDT")
        b.apply_snapshot(snap(1000))
        with self.assertRaises(OrderBookDesync):
            b.on_event(ev(1000, 1002, 999, bids=[(101.0, 1)]))

    def test_buffer_overflow_before_snapshot(self):
        b = LocalOrderBook("BTCUSDT", max_buffer=2)
        b.on_event(ev(1, 2, 0))
        b.on_event(ev(3, 4, 2))
        with self.assertRaises(OrderBookDesync):
            b.on_event(ev(5, 6, 4))

    def test_other_symbol_ignored(self):
        b = LocalOrderBook("BTCUSDT")
        b.on_event(S.DepthUpdateEvent("ETHUSDT", 1, 1, 2, 0, (), ()))
        self.assertEqual(b.state, BookState.EMPTY)


if __name__ == "__main__":
    unittest.main()
