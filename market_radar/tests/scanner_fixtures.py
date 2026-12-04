"""Generadores SINTÉTICOS y deterministas (semilla fija) para tests del scanner. No son datos de mercado reales."""
import random
from decimal import Decimal
from typing import Optional

from market_radar.domain.models import (BookLevel, BookTicker, Candle, Instrument, MarkPrice, OpenInterest,
                                        OrderBookSnapshot, Ticker24h, Universe)
from market_radar.scanner.models import InstrumentSnapshot

IV = 900_000
NOW = 1_700_000_000_000 - (1_700_000_000_000 % IV) + 40 * IV   # alineado a vela de 15m
NBARS = 300


def make_instrument(symbol="BTCUSDT", *, status="TRADING", universe=Universe.CRYPTO_PERP, rules=True) -> Instrument:
    d = Decimal("0.1") if rules else None
    return Instrument(symbol, symbol, "PERPETUAL", status, symbol[:-4], "USDT", "USDT", 2, 3, d, d, d, Decimal("1000"),
                      Decimal("5") if rules else None, 0, 4133404800000, "COIN", universe)


def make_candles(symbol, *, seed=1, n=NBARS, drift=0.0, vol=0.002, base=100.0, qv=3e6, now=NOW, last_open=False,
                 spike_last=False, step=IV):
    rnd = random.Random(seed)
    last_close_end = (now // step) * step          # fin de la última vela cerrada
    price, out = base, []
    for i in range(n):
        o = price
        price = o * (1 + drift + rnd.gauss(0, vol))
        hi, lo = max(o, price) * (1 + abs(rnd.gauss(0, vol / 2))), min(o, price) * (1 - abs(rnd.gauss(0, vol / 2)))
        open_t = last_close_end - (n - i) * step
        out.append(Candle(symbol, "15m", open_t, open_t + step - 1, o, hi, lo, price, 1000.0, qv * (0.8 + 0.4 * rnd.random()),
                          500, 0.0, 0.0, True))
    if spike_last:
        c = out[-1]
        out[-1] = Candle(c.symbol, c.interval, c.open_time_ms, c.close_time_ms, c.open, c.open * 1.5, c.open * 0.99, c.open * 1.4,
                         c.volume, c.quote_volume, c.trades, 0.0, 0.0, True)
    if last_open:
        c = out[-1]
        out[-1] = Candle(c.symbol, c.interval, c.open_time_ms, c.close_time_ms, c.open, c.high, c.low, c.close, c.volume,
                         c.quote_volume, c.trades, 0.0, 0.0, False)
    return out


def make_depth(price, *, per_level=30_000.0, levels=100, tick=0.01, now=NOW):
    """Libro simétrico: niveles de `per_level` USD cada `tick` relativo (1 bp por nivel por defecto)."""
    bids = tuple(BookLevel(price * (1 - 0.00005 - i * 0.0001), per_level / price) for i in range(levels))
    asks = tuple(BookLevel(price * (1 + 0.00005 + i * 0.0001), per_level / price) for i in range(levels))
    return OrderBookSnapshot("X", 1, now - 1000, bids, asks)


def make_snapshot(symbol="BTCUSDT", *, seed=1, now=NOW, drift=0.0, vol=0.002, qv24=5e8, spread_bps=1.0, funding=0.0001,
                  oi=True, depth_per_level=30_000.0, book_age=1000, mark_age=1000, depth_age=1000, index_dev_bps=2.0,
                  candle_kwargs: Optional[dict] = None, **inst_kw) -> InstrumentSnapshot:
    candles = make_candles(symbol, **{"seed": seed, "drift": drift, "vol": vol, "now": now, **(candle_kwargs or {})})
    px = candles[-1].close
    half = px * spread_bps / 2e4
    d = make_depth(px, per_level=depth_per_level, now=now - depth_age)
    return InstrumentSnapshot(
        make_instrument(symbol, **inst_kw),
        Ticker24h(symbol, 1.0, px, 1e6, qv24, 100000, now - 86_400_000, now - 5000),
        BookTicker(symbol, 1, px - half, 1.0, px + half, 1.0, now - book_age),
        MarkPrice(symbol, px, px * (1 - index_dev_bps / 1e4), funding, now + 3_600_000, now - mark_age),
        d, OpenInterest(symbol, 1e6, now - 10_000) if oi else None, tuple(candles))


def make_universe(n=10, now=NOW):
    """Universo variado y estable: parámetros distintos por instrumento."""
    return [make_snapshot(f"T{i:02d}USDT", seed=100 + i, now=now, vol=0.0015 + 0.0003 * i, drift=0.0002 * (i % 3 - 1),
                          qv24=2e7 * (3 + i), spread_bps=0.5 + 0.4 * i, funding=0.0001 * (i - 4),
                          depth_per_level=20_000 + 5_000 * i) for i in range(n)]
