"""Adaptador de intercambio (Binance USDⓈ-M Futures TESTNET) y contrato común.

Único punto de salida de peticiones firmadas: `BinanceTestnetAdapter._signed`, que llama a la barrera central.
Lista cerrada de (método, ruta). No hay retiros, transferencias ni gestión de claves.
Órdenes condicionales (STOP_MARKET / TAKE_PROFIT_MARKET) por el servicio Algo (`/fapi/v1/algoOrder`, campo `triggerPrice`)
según la migración de Binance de 2025-12-09. Modo de posición soportado: ONE-WAY (positionSide=BOTH).
NO VERIFICADO contra la testnet real en este entorno (sin red ni credenciales); ver informe.
"""
from __future__ import annotations

# La relación clientAlgoId / algoId / actualOrderId de las órdenes Algo disparadas NO se ha demostrado contra Testnet.
# Mientras sea False, `run_bot --testnet` (modo operativo) permanece bloqueado; solo la batería de integración puede validarla.
ALGO_RECONCILIATION_VALIDATED = False

# Estados Algo observados/documentados en el contrato; cualquier valor no reconocido se trata como no demostrado hasta validación Testnet.
ALGO_ACTIVE = frozenset({"NEW"})
ALGO_FIRED = frozenset({"TRIGGERING", "TRIGGERED", "FINISHED"})
ALGO_DEAD = frozenset({"CANCELED", "EXPIRED", "REJECTED"})

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from ..connectors.binance.errors import (BinanceAPIError, ConnectorError, ForbiddenEndpoint, IpBannedError, RateLimitError,
                                         TransientServerError, TransportError)
from ..connectors.binance.ratelimit import WeightLimiter
from ..connectors.binance.rest import TransportResponse
from ..logging_utils import get_logger, log_event
from .credentials import TestnetCredentials
from .guard import Environment, assert_order_allowed

TESTNET_URL = "https://testnet.binancefuture.com"
ALLOWED = frozenset({
    ("GET", "/fapi/v2/balance"), ("GET", "/fapi/v2/positionRisk"), ("GET", "/fapi/v1/openOrders"),
    ("GET", "/fapi/v1/order"), ("POST", "/fapi/v1/order"), ("DELETE", "/fapi/v1/order"),
    ("POST", "/fapi/v1/algoOrder"), ("GET", "/fapi/v1/openAlgoOrders"), ("GET", "/fapi/v1/algoOrder"),
    ("DELETE", "/fapi/v1/algoOrder"), ("GET", "/fapi/v1/userTrades"),
})
WRITE_METHODS = ("POST", "DELETE")
ORDER_NOT_FOUND = {-2013}
DUPLICATE_CLIENT_ID = {-4116}


class OrderOutcomeUnknown(Exception):
    """La petición pudo o no llegar al exchange (timeout/5xx). NUNCA reintentar a ciegas: consultar por clientOrderId."""


@dataclass(frozen=True)
class Balance:
    wallet: Decimal
    available: Decimal


@dataclass(frozen=True)
class PositionInfo:
    symbol: str
    qty: Decimal          # con signo: >0 LONG, <0 SHORT
    entry_price: Decimal
    unrealized: Optional[Decimal] = None     # PnL no realizado; None = el exchange no lo informó (NO equivale a cero)


@dataclass(frozen=True)
class OrderInfo:
    symbol: str
    client_id: str
    order_id: str
    status: str           # NEW | PARTIALLY_FILLED | FILLED | CANCELED | REJECTED | EXPIRED | TRIGGERED...
    side: str
    type: str
    qty: Decimal
    executed_qty: Decimal
    avg_price: Decimal
    is_algo: bool = False
    trigger_price: Optional[Decimal] = None
    # Identificadores Algo, siempre separados: order_id == algoId solo si is_algo; actual_order_id es el orderId de la orden
    # NORMAL creada al dispararse (vacío mientras no se haya disparado). Nunca se consideran intercambiables.
    actual_order_id: str = ""


@dataclass(frozen=True)
class Fill:
    symbol: str
    client_id: str
    side: str
    qty: Decimal
    price: Decimal
    fee: Decimal
    realized_pnl: Decimal
    time_ms: int
    order_id: str = ""


class ExchangeAdapter(ABC):
    environment: Environment
    base_url: str

    @abstractmethod
    def get_balance(self) -> Balance: ...
    @abstractmethod
    def get_positions(self) -> List[PositionInfo]: ...
    @abstractmethod
    def get_open_orders(self, symbol: Optional[str] = None) -> List[OrderInfo]: ...
    @abstractmethod
    def place_market(self, symbol: str, side: str, qty: Decimal, client_id: str, reduce_only: bool = False) -> OrderInfo: ...
    @abstractmethod
    def place_conditional(self, symbol: str, side: str, order_type: str, trigger_price: Decimal, qty: Decimal,
                          client_id: str) -> OrderInfo: ...
    @abstractmethod
    def get_order(self, symbol: str, client_id: str, algo: bool = False) -> Optional[OrderInfo]: ...
    @abstractmethod
    def cancel_order(self, symbol: str, client_id: str, algo: bool = False) -> bool: ...
    @abstractmethod
    def get_user_trades(self, symbol: str, start_ms: int, order_id: Optional[str] = None) -> List[Fill]: ...

    def get_order_by_id(self, symbol: str, order_id: str) -> Optional[OrderInfo]:
        """Orden NORMAL por orderId (p. ej. el actualOrderId de una orden Algo disparada). Sin implementar = no demostrable."""
        raise ConnectorError("get_order_by_id no implementado")


def _d(v: Any) -> Decimal:
    return Decimal(str(v if v not in (None, "") else 0))


def _order(j: Dict[str, Any], algo: bool = False) -> OrderInfo:
    if algo:
        # un algoStatus ausente NO se interpreta como NEW: queda UNKNOWN y el llamador lo trata como no demostrado
        return OrderInfo(j["symbol"], str(j.get("clientAlgoId") or ""), str(j.get("algoId") or ""), str(j.get("algoStatus") or "UNKNOWN"),
                         j["side"], str(j.get("orderType", j.get("type", ""))), _d(j.get("quantity")), _d(j.get("executedQty")),
                         _d(j.get("avgPrice")), True, _d(j.get("triggerPrice")), str(j.get("actualOrderId") or ""))
    return OrderInfo(j["symbol"], str(j.get("clientOrderId", "")), str(j.get("orderId", "")), str(j.get("status", "")), j["side"],
                     str(j.get("type", "")), _d(j.get("origQty")), _d(j.get("executedQty")), _d(j.get("avgPrice")))


def _fmt(d: Decimal) -> str:
    return format(d.normalize(), "f")


def urllib_signed_transport(method: str, url: str, headers: Dict[str, str], timeout: float) -> TransportResponse:
    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (host validado por la barrera)
            return TransportResponse(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as e:
        return TransportResponse(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read() or b"")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransportError(str(e)) from e


class BinanceTestnetAdapter(ExchangeAdapter):
    environment = Environment.TESTNET

    def __init__(self, creds: TestnetCredentials, base_url: str = TESTNET_URL, transport: Callable = urllib_signed_transport,
                 limiter: Optional[WeightLimiter] = None, clock_ms: Callable[[], int] = lambda: int(time.time() * 1000),
                 sleep: Callable[[float], None] = time.sleep, timeout_s: float = 10.0, max_read_retries: int = 3,
                 recv_window_ms: int = 5000):
        assert_order_allowed(self.environment, base_url)       # falla al construir si el destino no es testnet
        self._creds, self.base_url = creds, base_url.rstrip("/")
        self._transport, self._clock, self._sleep = transport, clock_ms, sleep
        self._timeout, self._retries, self._recv = timeout_s, max_read_retries, recv_window_ms
        self.limiter = limiter or WeightLimiter(1200, 0.6)
        self._log = get_logger("execution.testnet")

    def _scrub(self, text: str) -> str:
        """Elimina los valores literales de las credenciales (el servidor o un proxy podrían repetirlos en un mensaje)."""
        for v in (self._creds.api_secret, self._creds.api_key):
            if v:
                text = text.replace(v, "***REDACTED***")
        return text

    # ---- único punto de salida firmada ----
    def _signed(self, method: str, path: str, params: Dict[str, Any]) -> Any:
        if (method, path) not in ALLOWED:
            raise ForbiddenEndpoint(f"{method} {path} no permitido")
        assert_order_allowed(self.environment, self.base_url)                 # barrera en CADA petición
        is_write = method in WRITE_METHODS
        attempts = 1 if is_write else self._retries + 1                       # escrituras: nunca reintentar a ciegas
        last: Optional[Exception] = None
        for attempt in range(attempts):
            q = {k: v for k, v in params.items() if v is not None}
            q.update(timestamp=self._clock(), recvWindow=self._recv)
            qs = urllib.parse.urlencode(q)
            sig = hmac.new(self._creds.api_secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
            url = f"{self.base_url}{path}?{qs}&signature={sig}"
            self.limiter.acquire(1)
            try:
                resp = self._transport(method, url, {"X-MBX-APIKEY": self._creds.api_key}, self._timeout)
            except TransportError as e:
                if is_write:
                    raise OrderOutcomeUnknown(self._scrub(f"{method} {path}: {e}")) from None
                last = e
                self._sleep(min(4.0, 0.5 * 2 ** attempt))
                continue
            used = resp.headers.get("x-mbx-used-weight-1m")
            if used and used.isdigit():
                self.limiter.observe_server_weight(int(used))
            if resp.status == 200:
                return json.loads(resp.body or b"null")
            ra = resp.headers.get("retry-after")
            retry_after = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
            if resp.status == 429:
                self.limiter.cooldown(retry_after or 60.0)
                raise RateLimitError(retry_after)
            if resp.status == 418:
                self.limiter.ban(retry_after or 120.0)
                raise IpBannedError(retry_after)
            if resp.status >= 500:
                if is_write:
                    raise OrderOutcomeUnknown(f"{method} {path}: HTTP {resp.status}")
                last = TransientServerError(resp.status)
                self._sleep(min(4.0, 0.5 * 2 ** attempt))
                continue
            code, msg = None, resp.body[:200].decode("utf-8", "replace")
            try:
                j = json.loads(resp.body)
                code, msg = j.get("code"), str(j.get("msg", msg))
            except (ValueError, AttributeError):
                pass
            msg = self._scrub(msg)
            log_event(self._log, 30, "exchange_rejected", path=path, status=resp.status, code=code, msg=msg)
            raise BinanceAPIError(resp.status, code, msg)
        assert last is not None
        raise last

    # ---- lectura ----
    def get_balance(self) -> Balance:
        for row in self._signed("GET", "/fapi/v2/balance", {}):
            if row.get("asset") == "USDT":
                return Balance(_d(row.get("balance")), _d(row.get("availableBalance")))
        raise BinanceAPIError(200, None, "saldo USDT no encontrado")

    def get_positions(self) -> List[PositionInfo]:
        out = []
        for r in self._signed("GET", "/fapi/v2/positionRisk", {}):
            q = _d(r.get("positionAmt"))
            if q != 0:
                out.append(PositionInfo(r["symbol"], q, _d(r.get("entryPrice")),
                                        _d(r["unRealizedProfit"]) if r.get("unRealizedProfit") not in (None, "") else None))
        return out

    def get_open_orders(self, symbol: Optional[str] = None) -> List[OrderInfo]:
        regular = [_order(j) for j in self._signed("GET", "/fapi/v1/openOrders", {"symbol": symbol})]
        algo = [_order(j, True) for j in self._signed("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})]
        return regular + algo

    def get_order(self, symbol: str, client_id: str, algo: bool = False) -> Optional[OrderInfo]:
        path, key = ("/fapi/v1/algoOrder", "clientAlgoId") if algo else ("/fapi/v1/order", "origClientOrderId")
        params = {key: client_id}
        if not algo:  # Query Order normal exige symbol; Query Algo Order identifica por algoId o clientAlgoId.
            params["symbol"] = symbol
        try:
            return _order(self._signed("GET", path, params), algo)
        except BinanceAPIError as e:
            if e.code in ORDER_NOT_FOUND:
                return None
            raise

    def get_order_by_id(self, symbol: str, order_id: str) -> Optional[OrderInfo]:
        try:
            return _order(self._signed("GET", "/fapi/v1/order", {"symbol": symbol, "orderId": order_id}))
        except BinanceAPIError as e:
            if e.code in ORDER_NOT_FOUND:
                return None
            raise

    def get_user_trades(self, symbol: str, start_ms: int, order_id: Optional[str] = None) -> List[Fill]:
        params: Dict[str, Any] = {"symbol": symbol, "startTime": start_ms}
        if order_id:
            params["orderId"] = order_id
        return [Fill(r["symbol"], str(r.get("clientOrderId", "")), r["side"], _d(r["qty"]), _d(r["price"]),
                     _d(r.get("commission")), _d(r.get("realizedPnl")), int(r["time"]), str(r.get("orderId", "")))
                for r in self._signed("GET", "/fapi/v1/userTrades", params)]

    # ---- escritura ----
    def place_market(self, symbol: str, side: str, qty: Decimal, client_id: str, reduce_only: bool = False) -> OrderInfo:
        p = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": _fmt(qty), "newClientOrderId": client_id,
             "newOrderRespType": "RESULT"}
        if reduce_only:
            p["reduceOnly"] = "true"
        return _order(self._signed("POST", "/fapi/v1/order", p))

    def place_conditional(self, symbol: str, side: str, order_type: str, trigger_price: Decimal, qty: Decimal,
                          client_id: str) -> OrderInfo:
        if order_type not in ("STOP_MARKET", "TAKE_PROFIT_MARKET"):
            raise ForbiddenEndpoint(f"tipo condicional no permitido: {order_type}")
        p = {"algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": order_type, "triggerPrice": _fmt(trigger_price),
             "quantity": _fmt(qty), "reduceOnly": "true", "workingType": "MARK_PRICE", "clientAlgoId": client_id}
        return _order(self._signed("POST", "/fapi/v1/algoOrder", p), True)

    def cancel_order(self, symbol: str, client_id: str, algo: bool = False) -> bool:
        path, key = ("/fapi/v1/algoOrder", "clientAlgoId") if algo else ("/fapi/v1/order", "origClientOrderId")
        params = {key: client_id}
        if not algo:  # Cancel Order normal exige symbol; Cancel Algo Order no documenta ese parámetro.
            params["symbol"] = symbol
        try:
            self._signed("DELETE", path, params)
            return True
        except BinanceAPIError as e:
            if e.code in ORDER_NOT_FOUND:
                return False
            raise
