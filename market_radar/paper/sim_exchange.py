"""Exchange simulado en memoria (modo PAPER y pruebas). Implementa el mismo contrato que el adaptador de testnet.

Admite inyección de fallos para probar idempotencia y recuperación. Una sola posición por símbolo (one-way).
No es un modelo de microestructura: los fills de mercado se ejecutan al último precio fijado con `set_price`.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional

from ..connectors.binance.errors import BinanceAPIError, TransportError
from ..execution.adapter import (Balance, ExchangeAdapter, Fill, OrderInfo, OrderOutcomeUnknown, PositionInfo)
from ..execution.guard import Environment, assert_order_allowed


class SimExchange(ExchangeAdapter):
    environment = Environment.PAPER
    base_url = "sim://paper"

    def __init__(self, equity: float = 10_000.0, fee_bps: float = 5.0, start_ms: int = 0):
        assert_order_allowed(self.environment)
        self.cash = Decimal(str(equity))
        self.fee = Decimal(str(fee_bps)) / Decimal(10_000)
        self.prices: Dict[str, Decimal] = {}
        self.pos: Dict[str, PositionInfo] = {}
        self.orders: Dict[str, OrderInfo] = {}
        self.fills: List[Fill] = []
        self.t = start_ms
        self.fail_next: List[Exception] = []          # se lanza en la próxima ESCRITURA (antes de ejecutar)
        self.ghost_next_write = False                 # ejecuta la escritura pero informa de timeout
        self.fail_conditional = False
        self.adverse_slippage = Decimal(0)            # desplazamiento ADVERSO del precio de fill de mercado (precio absoluto)
        self.partial_fraction: Optional[Decimal] = None   # próxima orden de mercado: ejecuta solo esta fracción y queda abierta
        self.hide_order_queries = 0                   # get_order devuelve None N veces (exchange inconsistente)
        self.order_query_error: Optional[Exception] = None
        self.hide_unrealized = False
        self.drop_conditional_ack = False             # place_conditional "acepta" pero la orden no existe en el exchange
        self.ignore_reduce_only = False               # órdenes reduce-only aceptadas sin efecto (cierre que no se ejecuta)
        self.positions_error: Optional[Exception] = None
        self.calls: List[str] = []

    # ---- control del test ----
    def set_price(self, symbol: str, price: float) -> None:
        self.t += 1
        p = self.prices[symbol] = Decimal(str(price))
        for o in list(self.orders.values()):
            if o.symbol != symbol or not o.is_algo or o.status != "NEW" or symbol not in self.pos:
                continue
            tp = o.type == "TAKE_PROFIT_MARKET"
            hit = (p >= o.trigger_price) if (o.side == "SELL") == tp else (p <= o.trigger_price)
            if hit:
                # como en un exchange real, el disparo crea una orden NORMAL con otro id; la Algo conserva su clientAlgoId
                actual_cid, actual_id = f"act-{o.client_id}", f"ACT{o.order_id}"
                self._fill(symbol, o.side, o.qty, o.trigger_price, actual_cid, actual_id)
                self.orders[actual_cid] = OrderInfo(symbol, actual_cid, actual_id, "FILLED", o.side, "MARKET", o.qty, o.qty, o.trigger_price)
                from dataclasses import replace
                self.orders[o.client_id] = replace(o, status="TRIGGERED", executed_qty=o.qty, actual_order_id=actual_id)
                for s in [x for x in self.orders.values() if x.symbol == symbol and x.is_algo and x.status == "NEW"]:
                    self.orders[s.client_id] = _replace(s, "CANCELED")

    def _write_guard(self, name: str) -> None:
        self.calls.append(name)
        if self.fail_next:
            raise self.fail_next.pop(0)

    def _ghost(self) -> None:
        if self.ghost_next_write:
            self.ghost_next_write = False
            raise OrderOutcomeUnknown("timeout simulado tras ejecutar")

    # ---- contrato ----
    def get_balance(self) -> Balance:
        return Balance(self.cash, self.cash)

    def get_positions(self) -> List[PositionInfo]:
        if self.positions_error is not None:
            raise self.positions_error
        out = []
        for p in self.pos.values():
            if p.qty == 0:
                continue
            u = None if self.hide_unrealized else (self.prices[p.symbol] - p.entry_price) * p.qty
            out.append(PositionInfo(p.symbol, p.qty, p.entry_price, u))
        return out

    def get_open_orders(self, symbol: Optional[str] = None) -> List[OrderInfo]:
        return [o for o in self.orders.values() if o.status in ("NEW", "PARTIALLY_FILLED") and (symbol is None or o.symbol == symbol)]

    def get_order(self, symbol: str, client_id: str, algo: bool = False) -> Optional[OrderInfo]:
        if self.order_query_error is not None:
            raise self.order_query_error
        if self.hide_order_queries > 0:
            self.hide_order_queries -= 1
            return None
        o = self.orders.get(client_id)
        return o if o and o.symbol == symbol else None

    def get_order_by_id(self, symbol: str, order_id: str) -> Optional[OrderInfo]:
        if self.order_query_error is not None:
            raise self.order_query_error
        return next((o for o in self.orders.values() if not o.is_algo and o.order_id == order_id and o.symbol == symbol), None)

    def get_user_trades(self, symbol: str, start_ms: int, order_id: Optional[str] = None) -> List[Fill]:
        return [f for f in self.fills if f.symbol == symbol and f.time_ms >= start_ms and (not order_id or f.order_id == order_id)]

    def place_market(self, symbol, side, qty, client_id, reduce_only=False) -> OrderInfo:
        self._write_guard("market")
        if client_id in self.orders:
            raise BinanceAPIError(400, -4116, "ClientOrderId is duplicated")
        if symbol not in self.prices:
            raise BinanceAPIError(400, -1121, "Invalid symbol")
        cur = self.pos.get(symbol)
        if reduce_only and (cur is None or (cur.qty > 0) == (side == "BUY")):
            raise BinanceAPIError(400, -2022, "ReduceOnly Order is rejected")
        if reduce_only and self.ignore_reduce_only:
            o = OrderInfo(symbol, client_id, str(len(self.orders) + 1), "NEW", side, "MARKET", qty, Decimal(0), Decimal(0))
            self.orders[client_id] = o
            return o
        px = self.prices[symbol] + (self.adverse_slippage if side == "BUY" else -self.adverse_slippage)
        done, status = qty, "FILLED"
        if self.partial_fraction is not None:
            done, status, self.partial_fraction = qty * self.partial_fraction, "PARTIALLY_FILLED", None
        self._fill(symbol, side, done, px, client_id)
        o = OrderInfo(symbol, client_id, str(len(self.orders) + 1), status, side, "MARKET", qty, done, px)
        self.orders[client_id] = o
        self._ghost()
        return o

    def place_conditional(self, symbol, side, order_type, trigger_price, qty, client_id) -> OrderInfo:
        self._write_guard("conditional")
        if self.fail_conditional:
            raise BinanceAPIError(400, -2021, "Order would immediately trigger")
        if client_id in self.orders and self.orders[client_id].status == "NEW":     # único solo entre órdenes ABIERTAS
            raise BinanceAPIError(400, -4116, "ClientOrderId is duplicated")
        o = OrderInfo(symbol, client_id, str(len(self.orders) + 1), "NEW", side, order_type, qty, Decimal(0), Decimal(0), True,
                      trigger_price)
        if not self.drop_conditional_ack:
            self.orders[client_id] = o
        self._ghost()
        return o

    def cancel_order(self, symbol, client_id, algo=False) -> bool:
        self._write_guard("cancel")
        o = self.orders.get(client_id)
        if not o or o.status not in ("NEW", "PARTIALLY_FILLED"):
            return False
        self.orders[client_id] = _replace(o, "CANCELED")
        return True

    # ---- interno ----
    def _fill(self, symbol: str, side: str, qty: Decimal, px: Decimal, cid: str, order_id: str = "") -> None:
        signed = qty if side == "BUY" else -qty
        cur = self.pos.get(symbol)
        pnl = Decimal(0)
        if cur and cur.qty != 0 and (cur.qty > 0) != (signed > 0):
            closed = min(abs(cur.qty), qty)
            pnl = (px - cur.entry_price) * closed * (1 if cur.qty > 0 else -1)
        fee = px * qty * self.fee
        new_qty = (cur.qty if cur else Decimal(0)) + signed
        if cur and cur.qty != 0 and (cur.qty > 0) == (signed > 0):
            entry = (cur.entry_price * abs(cur.qty) + px * qty) / abs(new_qty)
        else:
            entry = px if (not cur or cur.qty == 0 or abs(signed) > abs(cur.qty)) else cur.entry_price
        self.pos[symbol] = PositionInfo(symbol, new_qty, entry)
        if new_qty == 0:
            del self.pos[symbol]
        self.cash += pnl - fee
        self.fills.append(Fill(symbol, cid, side, qty, px, fee, pnl, self.t, order_id))


def _replace(o: OrderInfo, status: str, executed: Optional[Decimal] = None) -> OrderInfo:
    from dataclasses import replace
    return replace(o, status=status, executed_qty=o.executed_qty if executed is None else executed)
