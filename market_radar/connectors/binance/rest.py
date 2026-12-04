"""Cliente REST público de Binance USDⓈ-M Futures. SOLO LECTURA.

- Solo GET sobre una lista cerrada de endpoints de datos de mercado (ALLOWED_PATHS).
- Sin firma, sin cabeceras de autenticación, sin claves.
- Lista de endpoints verificada contra el conector oficial de Binance (binance/binance-futures-connector-python,
  um_futures/market.py) y la documentación developers.binance.com (derivatives / usds-margined-futures).
"""
from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Protocol

from ...config import Settings, assert_live_disabled
from ...domain.models import (AggTrade, BookTicker, Candle, DataValidationError, ExchangeInfo, FundingRatePoint, MarkPrice,
                              OpenInterest, OpenInterestPoint, OrderBookSnapshot, Ticker24h)
from ...logging_utils import get_logger, log_event
from . import parsers as P
from .errors import (BinanceAPIError, ForbiddenEndpoint, GeoRestrictedError, IpBannedError, RateLimitError,
                     TransientServerError, TransportError)
from .ratelimit import WeightLimiter

ALLOWED_PATHS = frozenset({
    "/fapi/v1/ping", "/fapi/v1/time", "/fapi/v1/exchangeInfo", "/fapi/v1/depth", "/fapi/v1/trades",
    "/fapi/v1/aggTrades", "/fapi/v1/klines", "/fapi/v1/premiumIndex", "/fapi/v1/fundingRate", "/fapi/v1/fundingInfo",
    "/fapi/v1/ticker/24hr", "/fapi/v1/ticker/bookTicker", "/fapi/v1/openInterest", "/futures/data/openInterestHist",
})
VALID_DEPTH_LIMITS = (5, 10, 20, 50, 100, 500, 1000)
VALID_OI_PERIODS = ("5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d")


def endpoint_weight(path: str, params: Optional[Dict[str, Any]] = None) -> int:
    """Peso estimado por petición (presupuesto local; el servidor es la fuente autoritativa).
    Endpoints de peso 0 documentado se presupuestan como 1 por prudencia."""
    p = params or {}
    sym = "symbol" in p
    if path == "/fapi/v1/depth":
        lim = p.get("limit", 500)
        return 2 if lim <= 50 else 5 if lim <= 100 else 10 if lim <= 500 else 20
    if path == "/fapi/v1/klines":
        lim = p.get("limit", 500)
        return 1 if lim < 100 else 2 if lim < 500 else 5 if lim <= 1000 else 10
    if path == "/fapi/v1/trades":
        return 5
    if path == "/fapi/v1/aggTrades":
        return 20
    if path == "/fapi/v1/premiumIndex":
        return 1 if sym else 10
    if path == "/fapi/v1/ticker/24hr":
        return 1 if sym else 40
    if path == "/fapi/v1/ticker/bookTicker":
        return 2 if sym else 5
    return 1


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: Dict[str, str]
    body: bytes


class Transport(Protocol):
    def __call__(self, url: str, timeout: float) -> TransportResponse: ...


def urllib_transport(url: str, timeout: float) -> TransportResponse:
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "market-radar-futures/readonly"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (host validado en Settings)
            return TransportResponse(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as e:
        return TransportResponse(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read() or b"")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransportError(str(e)) from e


class BinanceUSDMPublicClient:
    def __init__(self, settings: Optional[Settings] = None, transport: Transport = urllib_transport,
                 limiter: Optional[WeightLimiter] = None, sleep: Callable[[float], None] = time.sleep,
                 rng: Optional[random.Random] = None, clock_ms: Callable[[], int] = lambda: int(time.time() * 1000)):
        assert_live_disabled()
        self.settings = settings or Settings()
        self._transport, self._sleep = transport, sleep
        self._rng = rng or random.Random()
        self._clock_ms = clock_ms
        self.limiter = limiter or WeightLimiter(self.settings.weight_limit_per_min, self.settings.weight_budget_fraction)
        self._log = get_logger("binance.rest", self.settings.log_level)
        self.requests_made = 0

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        if path not in ALLOWED_PATHS:
            raise ForbiddenEndpoint(f"endpoint no permitido: {path}")
        params = {k: v for k, v in (params or {}).items() if v is not None}
        weight = endpoint_weight(path, params)
        url = self.settings.rest_base_url + path + ("?" + urllib.parse.urlencode(params) if params else "")
        last_exc: Optional[Exception] = None
        for attempt in range(self.settings.http_max_retries + 1):
            self.limiter.acquire(weight)
            self.requests_made += 1
            t0 = time.monotonic()
            try:
                resp = self._transport(url, self.settings.http_timeout_s)
            except TransportError as e:
                last_exc = e
                log_event(self._log, 30, "transport_error", path=path, attempt=attempt, error=str(e))
                self._backoff(attempt)
                continue
            used = resp.headers.get("x-mbx-used-weight-1m")
            if used and used.isdigit():
                self.limiter.observe_server_weight(int(used))
            log_event(self._log, 20, "http_response", path=path, status=resp.status, weight=weight,
                      latency_ms=round((time.monotonic() - t0) * 1000, 1), used_weight_1m=used, attempt=attempt)
            if resp.status == 200:
                try:
                    return json.loads(resp.body)
                except ValueError as e:
                    raise DataValidationError(f"JSON inválido en {path}") from e
            self._raise_for_status(resp, path)
            last_exc = TransientServerError(resp.status)
            self._backoff(attempt)
        assert last_exc is not None
        raise last_exc

    def _raise_for_status(self, resp: TransportResponse, path: str) -> None:
        ra = resp.headers.get("retry-after")
        retry_after = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
        if resp.status == 429:
            self.limiter.cooldown(retry_after or 60.0)
            raise RateLimitError(retry_after)
        if resp.status == 418:
            self.limiter.ban(retry_after or 120.0)
            raise IpBannedError(retry_after)
        if resp.status == 451:
            raise GeoRestrictedError(f"{path}: acceso restringido por región/jurisdicción (HTTP 451)")
        if resp.status >= 500:
            return
        code, msg = None, resp.body[:200].decode("utf-8", "replace")
        try:
            j = json.loads(resp.body)
            code, msg = j.get("code"), str(j.get("msg", msg))
        except (ValueError, AttributeError):
            pass
        raise BinanceAPIError(resp.status, code, msg)

    def _backoff(self, attempt: int) -> None:
        if attempt < self.settings.http_max_retries:
            self._sleep(min(8.0, 0.5 * 2 ** attempt) * (0.5 + self._rng.random() / 2))

    # ---- utilidades ----
    def ping(self) -> bool:
        return self._get("/fapi/v1/ping") == {}

    def server_time_ms(self) -> int:
        return P.to_int(P._req(self._get("/fapi/v1/time"), "serverTime"))

    def exchange_info(self) -> ExchangeInfo:
        return P.parse_exchange_info(self._get("/fapi/v1/exchangeInfo"))

    # ---- precios y velas ----
    def klines(self, symbol: str, interval: str, limit: int = 500, start_ms: Optional[int] = None,
               end_ms: Optional[int] = None) -> List[Candle]:
        if not 1 <= limit <= 1500:
            raise ValueError("limit de klines debe estar en 1..1500")
        rows = self._get("/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit,
                                              "startTime": start_ms, "endTime": end_ms})
        return P.parse_klines(symbol, interval, rows, now_ms=self._clock_ms())

    def mark_price(self, symbol: str) -> MarkPrice:
        return P.parse_mark_price(self._get("/fapi/v1/premiumIndex", {"symbol": symbol}))

    def mark_prices(self) -> List[MarkPrice]:
        return [P.parse_mark_price(d) for d in self._get("/fapi/v1/premiumIndex")]

    def funding_history(self, symbol: str, limit: int = 100, start_ms: Optional[int] = None,
                        end_ms: Optional[int] = None) -> List[FundingRatePoint]:
        return P.parse_funding_history(self._get("/fapi/v1/fundingRate", {
            "symbol": symbol, "limit": limit, "startTime": start_ms, "endTime": end_ms}))

    def funding_info(self) -> List[Dict[str, Any]]:
        """Símbolos con ajuste de cap/floor/intervalo de funding (devuelto sin normalizar)."""
        return self._get("/fapi/v1/fundingInfo")

    def open_interest(self, symbol: str) -> OpenInterest:
        return P.parse_open_interest(self._get("/fapi/v1/openInterest", {"symbol": symbol}))

    def open_interest_hist(self, symbol: str, period: str = "5m", limit: int = 30) -> List[OpenInterestPoint]:
        if period not in VALID_OI_PERIODS:
            raise ValueError(f"period inválido: {period}")
        return P.parse_open_interest_hist(self._get("/futures/data/openInterestHist", {
            "symbol": symbol, "period": period, "limit": limit}))

    def ticker_24h(self, symbol: Optional[str] = None) -> List[Ticker24h]:
        d = self._get("/fapi/v1/ticker/24hr", {"symbol": symbol})
        return [P.parse_ticker_24h(x) for x in (d if isinstance(d, list) else [d])]

    def book_ticker(self, symbol: Optional[str] = None) -> List[BookTicker]:
        d = self._get("/fapi/v1/ticker/bookTicker", {"symbol": symbol})
        return [P.parse_book_ticker(x) for x in (d if isinstance(d, list) else [d])]

    # ---- libro y trades ----
    def depth(self, symbol: str, limit: int = 500) -> OrderBookSnapshot:
        if limit not in VALID_DEPTH_LIMITS:
            raise ValueError(f"limit de depth debe ser uno de {VALID_DEPTH_LIMITS}")
        return P.parse_depth_snapshot(symbol, self._get("/fapi/v1/depth", {"symbol": symbol, "limit": limit}))

    def agg_trades(self, symbol: str, limit: int = 500, from_id: Optional[int] = None,
                   start_ms: Optional[int] = None, end_ms: Optional[int] = None) -> List[AggTrade]:
        if not 1 <= limit <= 1000:
            raise ValueError("limit de aggTrades debe estar en 1..1000")
        rows = self._get("/fapi/v1/aggTrades", {"symbol": symbol, "limit": limit, "fromId": from_id,
                                                 "startTime": start_ms, "endTime": end_ms})
        return [P.parse_agg_trade_rest(symbol, r) for r in rows]
