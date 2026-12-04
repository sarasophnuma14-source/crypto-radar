"""Nombres de streams, enrutado /public|/market y decodificación de eventos WebSocket públicos.

Enrutado según el aviso oficial "Important WebSocket Change Notice" de Binance USDⓈ-M Futures:
  /public  -> datos de alta frecuencia: bookTicker, !bookTicker, depth parcial y diferencial
  /market  -> datos de mercado regulares: aggTrade, markPrice, kline, tickers...
  /private -> datos de usuario: NO soportado ni construible en este módulo.
Los formatos de payload (aggTrade, kline, markPrice, bookTicker, depthUpdate U/u/pu) siguen la documentación oficial.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ...domain.models import (AggTrade, BookLevel, BookTicker, Candle, DataValidationError, MarkPrice)
from .errors import StreamError
from .parsers import _req, to_float, to_int

_PUBLIC_RE = re.compile(r"^(?:[a-z0-9]+@bookTicker|!bookTicker|[a-z0-9]+@depth(?:\d+)?(?:@(?:100|250|500)ms)?)$")
_MARKET_RE = re.compile(
    r"^[a-z0-9]+@(?:aggTrade|kline_(?:1m|3m|5m|15m|30m|1h|2h|4h|6h|8h|12h|1d)|markPrice(?:@1s)?|miniTicker|ticker)$"
    r"|^!(?:markPrice@arr(?:@1s)?|miniTicker@arr|ticker@arr)$")


def route_for(stream: str) -> str:
    if _PUBLIC_RE.match(stream):
        return "public"
    if _MARKET_RE.match(stream):
        return "market"
    raise StreamError(f"stream no permitido o desconocido: {stream!r}")


def split_by_route(streams: List[str]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for s in streams:
        out.setdefault(route_for(s), []).append(s)
    return out


def build_url(ws_base: str, route: str, streams: List[str]) -> str:
    if route not in ("public", "market"):
        raise StreamError(f"ruta no permitida: {route}")
    if not streams:
        raise StreamError("sin streams")
    if any(route_for(s) != route for s in streams):
        raise StreamError("streams de rutas distintas en una misma conexión")
    return f"{ws_base.rstrip('/')}/{route}/stream?streams={'/'.join(streams)}"


def kline_stream(symbol: str, interval: str) -> str:
    return f"{symbol.lower()}@kline_{interval}"


def agg_trade_stream(symbol: str) -> str:
    return f"{symbol.lower()}@aggTrade"


def mark_price_stream(symbol: str) -> str:
    return f"{symbol.lower()}@markPrice"


def book_ticker_stream(symbol: str) -> str:
    return f"{symbol.lower()}@bookTicker"


def depth_stream(symbol: str, speed_ms: Optional[int] = 100) -> str:
    return f"{symbol.lower()}@depth" + (f"@{speed_ms}ms" if speed_ms else "")


# ---- eventos ----
@dataclass(frozen=True, slots=True)
class KlineEvent:
    event_time_ms: int
    candle: Candle


@dataclass(frozen=True, slots=True)
class AggTradeEvent:
    event_time_ms: int
    trade: AggTrade


@dataclass(frozen=True, slots=True)
class MarkPriceEvent:
    event_time_ms: int
    mark: MarkPrice


@dataclass(frozen=True, slots=True)
class BookTickerEvent:
    event_time_ms: Optional[int]
    ticker: BookTicker


@dataclass(frozen=True, slots=True)
class DepthUpdateEvent:
    symbol: str
    event_time_ms: int
    first_id: int  # U
    final_id: int  # u
    prev_final_id: int  # pu
    bids: Tuple[BookLevel, ...]
    asks: Tuple[BookLevel, ...]


@dataclass(frozen=True, slots=True)
class UnknownEvent:
    raw: Any


@dataclass(frozen=True, slots=True)
class StreamReset:
    """Evento sintético: la conexión se reinició; todo estado incremental (libros, secuencias) debe reinicializarse."""
    reason: str


Event = Any


def _levels(raw: Any) -> Tuple[BookLevel, ...]:
    out = []
    for lv in raw or []:
        if not isinstance(lv, (list, tuple)) or len(lv) < 2:
            raise DataValidationError("nivel de libro inválido")
        out.append(BookLevel(to_float(lv[0]), to_float(lv[1])))
    return tuple(out)


def decode_message(raw: Any) -> Event:
    """Decodifica un mensaje (str/bytes JSON) de un stream combinado o directo."""
    try:
        msg = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except ValueError as e:
        raise DataValidationError("JSON inválido en WebSocket") from e
    if isinstance(msg, dict) and "data" in msg and "stream" in msg:
        msg = msg["data"]
    if not isinstance(msg, dict):
        return UnknownEvent(msg)
    e = msg.get("e")
    if e == "kline":
        k = _req(msg, "k", "kline")
        c = Candle(str(_req(k, "s")), str(_req(k, "i")), to_int(_req(k, "t")), to_int(_req(k, "T")),
                   to_float(_req(k, "o")), to_float(_req(k, "h")), to_float(_req(k, "l")), to_float(_req(k, "c")),
                   to_float(_req(k, "v")), to_float(_req(k, "q")), to_int(_req(k, "n")), to_float(_req(k, "V")),
                   to_float(_req(k, "Q")), bool(_req(k, "x")))
        return KlineEvent(to_int(_req(msg, "E")), c)
    if e == "aggTrade":
        t = AggTrade(str(_req(msg, "s")), to_int(_req(msg, "a")), to_float(_req(msg, "p")), to_float(_req(msg, "q")),
                     to_int(_req(msg, "f")), to_int(_req(msg, "l")), to_int(_req(msg, "T")), bool(_req(msg, "m")))
        return AggTradeEvent(to_int(_req(msg, "E")), t)
    if e == "markPriceUpdate":
        idx = msg.get("i")
        rate = msg.get("r")
        m = MarkPrice(str(_req(msg, "s")), to_float(_req(msg, "p")), None if idx in (None, "") else to_float(idx),
                      None if rate in (None, "") else to_float(rate), msg.get("T") or None, to_int(_req(msg, "E")))
        return MarkPriceEvent(m.time_ms, m)
    if e == "bookTicker":
        bt = BookTicker(str(_req(msg, "s")), msg.get("u"), to_float(_req(msg, "b")), to_float(_req(msg, "B")),
                        to_float(_req(msg, "a")), to_float(_req(msg, "A")), msg.get("T") or msg.get("E"))
        return BookTickerEvent(msg.get("E"), bt)
    if e == "depthUpdate":
        return DepthUpdateEvent(str(_req(msg, "s")), to_int(_req(msg, "E")), to_int(_req(msg, "U")),
                                to_int(_req(msg, "u")), to_int(_req(msg, "pu")), _levels(msg.get("b")), _levels(msg.get("a")))
    return UnknownEvent(msg)


class SequenceTracker:
    """Detecta duplicados, desorden y huecos en aggTrade (ids consecutivos por símbolo)."""

    def __init__(self) -> None:
        self._last: Dict[str, int] = {}

    def reset(self) -> None:
        self._last.clear()

    def check(self, symbol: str, agg_id: int) -> str:
        last = self._last.get(symbol)
        if last is None or agg_id == last + 1:
            self._last[symbol] = agg_id
            return "ok"
        if agg_id <= last:
            return "duplicate" if agg_id == last else "out_of_order"
        self._last[symbol] = agg_id
        return "gap"
