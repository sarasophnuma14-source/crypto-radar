"""Normalización de respuestas REST y eventos WS a modelos de dominio. Estricta: campo ausente -> DataValidationError."""
from __future__ import annotations

import math
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional

from ...domain.models import (AggTrade, BookLevel, BookTicker, Candle, DataValidationError, ExchangeInfo, FundingRatePoint,
                              Instrument, MarkPrice, OpenInterest, OpenInterestPoint, OrderBookSnapshot, RateLimitRule,
                              Ticker24h, Universe)


def _req(d: Dict[str, Any], key: str, ctx: str = "") -> Any:
    if not isinstance(d, dict) or key not in d or d[key] is None:
        raise DataValidationError(f"campo ausente '{key}' {ctx}".strip())
    return d[key]


def to_float(v: Any, ctx: str = "") -> float:
    try:
        f = float(v)
    except (TypeError, ValueError) as e:
        raise DataValidationError(f"número inválido {v!r} {ctx}".strip()) from e
    if not math.isfinite(f):
        raise DataValidationError(f"número no finito {v!r} {ctx}".strip())
    return f


def to_int(v: Any, ctx: str = "") -> int:
    try:
        return int(v)
    except (TypeError, ValueError) as e:
        raise DataValidationError(f"entero inválido {v!r} {ctx}".strip()) from e


def _dec(v: Any) -> Optional[Decimal]:
    try:
        d = Decimal(str(v))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def classify_universe(contract_type: str) -> Universe:
    """PERPETUAL -> cripto. Los contratos de entrega no se operan. Cualquier valor desconocido (incluido un posible
    tipo TradFi) queda UNKNOWN/TRADFI hasta verificarlo contra la documentación y el adaptador TradFi."""
    ct = (contract_type or "").upper()
    if ct == "PERPETUAL":
        return Universe.CRYPTO_PERP
    if "TRADIFI" in ct:
        return Universe.TRADIFI_PERP
    if ct in {"CURRENT_MONTH", "NEXT_MONTH", "CURRENT_QUARTER", "NEXT_QUARTER", "CURRENT_QUARTER_DELIVERING"}:
        return Universe.DELIVERY
    return Universe.UNKNOWN


def parse_instrument(s: Dict[str, Any]) -> Instrument:
    symbol = str(_req(s, "symbol"))
    filters = {f.get("filterType"): f for f in s.get("filters") or [] if isinstance(f, dict)}
    pf, lot, mn = filters.get("PRICE_FILTER", {}), filters.get("LOT_SIZE", {}), filters.get("MIN_NOTIONAL", {})
    ct = str(s.get("contractType") or "")
    return Instrument(
        symbol=symbol, pair=str(s.get("pair") or symbol), contract_type=ct, status=str(s.get("status") or "UNKNOWN"),
        base_asset=str(s.get("baseAsset") or ""), quote_asset=str(s.get("quoteAsset") or ""),
        margin_asset=str(s.get("marginAsset") or ""),
        price_precision=s.get("pricePrecision"), quantity_precision=s.get("quantityPrecision"),
        tick_size=_dec(pf.get("tickSize")), step_size=_dec(lot.get("stepSize")),
        min_qty=_dec(lot.get("minQty")), max_qty=_dec(lot.get("maxQty")),
        min_notional=_dec(mn.get("notional", mn.get("minNotional"))),
        onboard_ts_ms=s.get("onboardDate"), delivery_ts_ms=s.get("deliveryDate"),
        underlying_type=s.get("underlyingType"), universe=classify_universe(ct))


def parse_exchange_info(d: Dict[str, Any]) -> ExchangeInfo:
    syms = _req(d, "symbols", "exchangeInfo")
    if not isinstance(syms, list):
        raise DataValidationError("exchangeInfo.symbols no es lista")
    limits = tuple(RateLimitRule(str(r.get("rateLimitType")), str(r.get("interval")), to_int(r.get("intervalNum", 1)),
                                 to_int(r.get("limit", 0))) for r in d.get("rateLimits") or [])
    return ExchangeInfo(d.get("serverTime"), limits, tuple(parse_instrument(s) for s in syms))


def parse_kline_row(symbol: str, interval: str, row: List[Any], closed: bool = True) -> Candle:
    if not isinstance(row, (list, tuple)) or len(row) < 11:
        raise DataValidationError(f"fila de vela inválida para {symbol}")
    return Candle(symbol, interval, to_int(row[0]), to_int(row[6]), to_float(row[1]), to_float(row[2]), to_float(row[3]),
                  to_float(row[4]), to_float(row[5]), to_float(row[7]), to_int(row[8]), to_float(row[9]),
                  to_float(row[10]), closed)


def parse_klines(symbol: str, interval: str, rows: List[Any], now_ms: Optional[int] = None) -> List[Candle]:
    """`closed` se deduce de close_time < now_ms cuando se conoce la hora; si no, se asume cerrada salvo la última."""
    if not isinstance(rows, list):
        raise DataValidationError("klines no es lista")
    out = [parse_kline_row(symbol, interval, r) for r in rows]
    if now_ms is not None:
        out = [c if c.close_time_ms < now_ms else replace(c, closed=False) for c in out]
    return out


def _levels(raw: Iterable[Any]) -> tuple:
    out = []
    for lv in raw:
        if not isinstance(lv, (list, tuple)) or len(lv) < 2:
            raise DataValidationError("nivel de libro inválido")
        out.append(BookLevel(to_float(lv[0]), to_float(lv[1])))
    return tuple(out)


def parse_depth_snapshot(symbol: str, d: Dict[str, Any]) -> OrderBookSnapshot:
    return OrderBookSnapshot(symbol, to_int(_req(d, "lastUpdateId", "depth")), d.get("T") or d.get("E"),
                             _levels(_req(d, "bids", "depth")), _levels(_req(d, "asks", "depth")))


def parse_book_ticker(d: Dict[str, Any]) -> BookTicker:
    return BookTicker(str(_req(d, "symbol" if "symbol" in d else "s")), d.get("lastUpdateId", d.get("u")),
                      to_float(_req(d, "bidPrice" if "bidPrice" in d else "b")),
                      to_float(_req(d, "bidQty" if "bidQty" in d else "B")),
                      to_float(_req(d, "askPrice" if "askPrice" in d else "a")),
                      to_float(_req(d, "askQty" if "askQty" in d else "A")), d.get("time", d.get("T")))


def parse_mark_price(d: Dict[str, Any]) -> MarkPrice:
    def opt(k):
        v = d.get(k)
        return None if v in (None, "") else to_float(v)

    return MarkPrice(str(_req(d, "symbol")), to_float(_req(d, "markPrice")), opt("indexPrice"),
                     opt("lastFundingRate"), d.get("nextFundingTime") or None, to_int(_req(d, "time")))


def parse_funding_history(rows: List[Any]) -> List[FundingRatePoint]:
    if not isinstance(rows, list):
        raise DataValidationError("fundingRate no es lista")
    return [FundingRatePoint(str(_req(r, "symbol")), to_int(_req(r, "fundingTime")), to_float(_req(r, "fundingRate")),
                             None if r.get("markPrice") in (None, "") else to_float(r["markPrice"])) for r in rows]


def parse_open_interest(d: Dict[str, Any]) -> OpenInterest:
    return OpenInterest(str(_req(d, "symbol")), to_float(_req(d, "openInterest")), to_int(_req(d, "time")))


def parse_open_interest_hist(rows: List[Any]) -> List[OpenInterestPoint]:
    if not isinstance(rows, list):
        raise DataValidationError("openInterestHist no es lista")
    return [OpenInterestPoint(str(_req(r, "symbol")), to_float(_req(r, "sumOpenInterest")),
                              to_float(_req(r, "sumOpenInterestValue")), to_int(_req(r, "timestamp"))) for r in rows]


def parse_agg_trade_rest(symbol: str, d: Dict[str, Any]) -> AggTrade:
    return AggTrade(symbol, to_int(_req(d, "a")), to_float(_req(d, "p")), to_float(_req(d, "q")), to_int(_req(d, "f")),
                    to_int(_req(d, "l")), to_int(_req(d, "T")), bool(_req(d, "m")))


def parse_ticker_24h(d: Dict[str, Any]) -> Ticker24h:
    return Ticker24h(str(_req(d, "symbol")), to_float(_req(d, "priceChangePercent")), to_float(_req(d, "lastPrice")),
                     to_float(_req(d, "volume")), to_float(_req(d, "quoteVolume")), to_int(_req(d, "count")),
                     to_int(_req(d, "openTime")), to_int(_req(d, "closeTime")))
