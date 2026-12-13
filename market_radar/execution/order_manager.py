"""Gestor de órdenes: valida, dimensiona, envía entrada + SL + TP de forma idempotente y detecta cierres.

Idempotencia: el `signal_id` determinista se reserva en el almacén (`claim_signal`) ANTES de enviar nada y los
`clientOrderId` derivan de él. Tras un timeout/5xx jamás se reenvía a ciegas: se consulta por clientOrderId.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from ..connectors.binance.errors import BinanceAPIError, ConnectorError
from ..domain.models import Instrument
from ..persistence.store import AuditStore, SignalStatus
from ..risk.manager import Rejection, RiskManager, RiskParams, SizingPlan, build_plan, round_down, round_up
from ..strategies.ema20_retest import Signal
from .adapter import ExchangeAdapter, OrderInfo, OrderOutcomeUnknown
from .guard import assert_order_allowed

PREFIX = "mr"


def client_id(signal_id: str, role: str) -> str:
    """role: E entrada, S stop, T take profit, X cierre de emergencia. <= 36 caracteres válidos para Binance."""
    return f"{PREFIX}{hashlib.sha1(signal_id.encode()).hexdigest()[:20]}-{role}"


@dataclass(frozen=True)
class ExecResult:
    status: str            # OPEN | REJECTED | DUPLICATE | FAILED | BLOCKED
    reason: str = ""
    plan: Optional[SizingPlan] = None


def _side(direction: str, entry: bool) -> str:
    return ("BUY" if direction == "LONG" else "SELL") if entry else ("SELL" if direction == "LONG" else "BUY")


class OrderManager:
    def __init__(self, adapter: ExchangeAdapter, store: AuditStore, risk: RiskManager,
                 instruments: Callable[[str], Optional[Instrument]], entries_allowed: Callable[[], bool] = lambda: True,
                 clock_ms: Callable[[], int] = lambda: int(time.time() * 1000), poll_attempts: int = 3,
                 sleep: Callable[[float], None] = time.sleep):
        self.ex, self.store, self.risk, self._inst = adapter, store, risk, instruments
        self._entries_ok, self._clock, self._poll, self._sleep = entries_allowed, clock_ms, poll_attempts, sleep

    # ---------------------------------------------------------------- entrada
    def submit(self, sig: Signal, entry_ref: float) -> ExecResult:
        assert_order_allowed(self.ex.environment, self.ex.base_url)           # barrera central (falla cerrada)
        sid, sym = sig.signal_id, sig.symbol
        if not self.store.claim_signal(sid, sym, sig.direction):
            self.store.append("SIGNAL_DUPLICATE", symbol=sym, direction=sig.direction, signal_id=sid)
            return ExecResult("DUPLICATE", "signal_id ya procesado")
        self.store.append("SIGNAL_CONFIRMED", symbol=sym, direction=sig.direction, signal_id=sid, ema20=sig.ema,
                          breakout_price=sig.breakout_price, retest_price=sig.retest_price, confirm_price=sig.confirm_price,
                          stop_price=sig.stop_price, entry_reason=sig.reason)
        if not self._entries_ok():
            return self._reject(sig, Rejection("SYSTEM_NOT_READY", "datos/stream no saludables"), "BLOCKED")
        try:
            inst = self._inst(sym)
            if inst is None or not inst.is_trading or not inst.rules_complete:
                return self._reject(sig, Rejection("INSTRUMENT_RULES_UNAVAILABLE", sym))
            if any(p.symbol == sym for p in self.ex.get_positions()) or self.ex.get_open_orders(sym):
                return self._reject(sig, Rejection("EXISTING_POSITION_OR_ORDERS", sym))
            bal = self.ex.get_balance()
            equity, avail = float(bal.available), float(bal.available)
            plan = build_plan(sym, sig.direction, entry_ref, sig.stop_price, equity, inst, self.risk.p)
            if isinstance(plan, Rejection):
                return self._reject(sig, plan)
            rej = self.risk.check_entry(plan, equity, avail, self._clock())
            if rej:
                return self._reject(sig, rej)
        except (ConnectorError, OrderOutcomeUnknown) as e:
            return self._reject(sig, Rejection("EXCHANGE_ERROR", f"{type(e).__name__}: {e}"), "FAILED")
        return self._enter(sig, plan, inst)

    def _reject(self, sig: Signal, r: Rejection, status: str = "REJECTED") -> ExecResult:
        self.store.set_status(sig.signal_id, SignalStatus.FAILED if status == "FAILED" else SignalStatus.REJECTED,
                              result={"reason": r.reason, "detail": r.detail})
        self.store.append("ORDER_REJECTED", symbol=sig.symbol, direction=sig.direction, signal_id=sig.signal_id,
                          reason=r.reason, detail=r.detail)
        return ExecResult(status, r.reason)

    def _plan_dict(self, plan: SizingPlan, sig: Signal) -> Dict:
        return {"symbol": plan.symbol, "direction": plan.direction, "qty": str(plan.quantity), "entry_ref": str(plan.entry_ref),
                "entry_effective": str(plan.entry_effective), "stop": str(plan.stop_price), "tp": str(plan.take_profit),
                "risk_budget": plan.risk_budget, "est_risk": plan.est_risk, "est_fees": plan.est_fees_round_trip,
                "est_slippage": plan.est_slippage_cost, "notional": plan.notional, "opened_ms": self._clock()}

    def _enter(self, sig: Signal, plan: SizingPlan, inst: Instrument) -> ExecResult:
        sid, sym, d = sig.signal_id, sig.symbol, sig.direction
        pd = self._plan_dict(plan, sig)
        self.store.set_status(sid, SignalStatus.ENTRY_SENT, plan=pd)          # persistido ANTES de enviar
        cid = client_id(sid, "E")
        self.store.append("ENTRY_SENT", symbol=sym, direction=d, signal_id=sid, order_id=cid, qty=str(plan.quantity),
                          est_risk=plan.est_risk)
        try:
            o = self.ex.place_market(sym, _side(d, True), plan.quantity, cid)
        except OrderOutcomeUnknown:
            o = self._resolve(sym, cid)
            if o is None:
                self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "ENTRY_OUTCOME_UNKNOWN_NOT_FOUND"})
                self.store.append("ENTRY_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason="no encontrada tras timeout")
                return ExecResult("FAILED", "ENTRY_OUTCOME_UNKNOWN_NOT_FOUND")
        except (BinanceAPIError, ConnectorError) as e:
            self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "ENTRY_REJECTED", "detail": str(e)})
            self.store.append("ENTRY_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason=str(e))
            return ExecResult("FAILED", "ENTRY_REJECTED")
        o = self._await_fill(sym, cid, o)
        if o.executed_qty <= 0:
            self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "NOT_FILLED"})
            self.store.append("ENTRY_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason="sin ejecución")
            return ExecResult("FAILED", "NOT_FILLED")
        if not self._position_confirmed(sym, d):
            # la respuesta de la orden no basta: sin posición real visible no se protege ni se da por abierta.
            # El registro queda en ENTRY_SENT para que el Reconciler lo resuelva contra el exchange.
            self.store.append("ENTRY_UNVERIFIED", symbol=sym, direction=d, signal_id=sid, order_id=cid)
            return ExecResult("FAILED", "FILL_UNVERIFIED")
        fill = o.avg_price if o.avg_price > 0 else plan.entry_ref
        pd.update(fill_price=str(fill), filled_qty=str(o.executed_qty), entry_order=cid,
                  slippage=float((fill - plan.entry_ref) * o.executed_qty * (1 if d == "LONG" else -1)))
        self.store.append("ENTRY_FILLED", symbol=sym, direction=d, signal_id=sid, order_id=cid, price=str(fill),
                          qty=str(o.executed_qty), slippage=pd["slippage"])
        return self._protect(sig.signal_id, sym, d, o.executed_qty, fill, Decimal(pd["stop"]), inst, pd)

    def _position_confirmed(self, sym: str, d: str) -> bool:
        for _ in range(self._poll):
            try:
                if any(p.symbol == sym and (p.qty > 0) == (d == "LONG") and p.qty != 0 for p in self.ex.get_positions()):
                    return True
            except ConnectorError:
                pass
            self._sleep(0.2)
        return False

    def _await_fill(self, sym: str, cid: str, o: OrderInfo) -> OrderInfo:
        for _ in range(self._poll):
            if o.status == "FILLED":
                return o
            self._sleep(0.2)
            o = self.ex.get_order(sym, cid) or o
        if o.status not in ("FILLED",):
            try:
                self.ex.cancel_order(sym, cid)
            except ConnectorError:
                pass
            o = self.ex.get_order(sym, cid) or o
        return o

    def _resolve(self, sym: str, cid: str, algo: bool = False) -> Optional[OrderInfo]:
        for _ in range(self._poll):
            try:
                o = self.ex.get_order(sym, cid, algo)
            except ConnectorError:
                o = None
            if o is not None:
                return o
            self._sleep(0.2)
        return None

    def _protect(self, sid: str, sym: str, d: str, qty: Decimal, fill: Decimal, stop: Decimal, inst: Instrument,
                 pd: Dict) -> ExecResult:
        """Coloca SL (obligatorio) y TP desde el riesgo EFECTIVO de la entrada. El stop nunca se ensancha."""
        long = d == "LONG"
        if (long and stop >= fill) or (not long and stop <= fill):
            return self._emergency_close(sid, sym, d, qty, "STOP_INVALID_AFTER_FILL", pd)
        r = fill - stop if long else stop - fill
        tp_raw = fill + Decimal(str(self.risk.p.rr)) * r if long else fill - Decimal(str(self.risk.p.rr)) * r
        tp = round_up(tp_raw, inst.tick_size) if long else round_down(tp_raw, inst.tick_size)
        pd.update(tp=str(tp), qty=str(qty), r_effective=str(r))
        sl_id, tp_id = client_id(sid, "S"), client_id(sid, "T")
        if not self._place_cond(sym, _side(d, False), "STOP_MARKET", stop, qty, sl_id, sid):
            return self._emergency_close(sid, sym, d, qty, "STOP_NOT_PLACED", pd)
        if not self._place_cond(sym, _side(d, False), "TAKE_PROFIT_MARKET", tp, qty, tp_id, sid):
            self.store.append("TP_MISSING", symbol=sym, signal_id=sid, reason="posición protegida solo por SL")
            pd["tp_missing"] = True
        pd.update(sl_order=sl_id, tp_order=tp_id)
        self.store.set_status(sid, SignalStatus.OPEN, plan=pd)
        self.risk.record_open(sym, float(qty * fill))
        self.store.put("risk", self.risk.snapshot())
        self.store.append("POSITION_OPEN", symbol=sym, direction=d, signal_id=sid, stop=str(stop), tp=str(tp), qty=str(qty),
                          est_risk=pd["est_risk"], fees_est=pd["est_fees"])
        return ExecResult("OPEN", plan=None)

    def _place_cond(self, sym, side, typ, price, qty, cid, sid) -> bool:
        for attempt in range(2):
            try:
                self.ex.place_conditional(sym, side, typ, price, qty, cid)
                self.store.append("PROTECTIVE_PLACED", symbol=sym, signal_id=sid, order_id=cid, kind=typ, price=str(price))
                return True
            except OrderOutcomeUnknown:
                o = self._resolve(sym, cid, True)
                if o is not None and o.status == "NEW":
                    return True
            except BinanceAPIError as e:
                if e.code == -4116:                                                  # ya abierta con ese id: idempotente
                    o = self._resolve(sym, cid, True)
                    if o is not None and o.status == "NEW":
                        return True
                self.store.append("PROTECTIVE_FAILED", symbol=sym, signal_id=sid, order_id=cid, kind=typ, reason=str(e))
            except ConnectorError as e:
                self.store.append("PROTECTIVE_FAILED", symbol=sym, signal_id=sid, order_id=cid, kind=typ, reason=str(e))
        return False

    def _emergency_close(self, sid: str, sym: str, d: str, qty: Decimal, why: str, pd: Dict) -> ExecResult:
        cid = client_id(sid, "X")
        try:
            self.ex.place_market(sym, _side(d, False), qty, cid, reduce_only=True)
            self.store.append("EMERGENCY_CLOSE", symbol=sym, signal_id=sid, order_id=cid, reason=why)
        except (ConnectorError, OrderOutcomeUnknown) as e:
            self.store.append("EMERGENCY_CLOSE_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason=f"{why}: {e}")
            self.risk.s.manual_halt = True            # posición posiblemente desprotegida: detener nuevas entradas
        self.store.set_status(sid, SignalStatus.FAILED, plan=pd, result={"reason": why})
        return ExecResult("FAILED", why)

    # ---------------------------------------------------------------- cierres
    def sync_closed(self) -> List[Dict]:
        """Detecta posiciones OPEN que ya no existen en el exchange y registra resultado neto de comisiones."""
        open_syms = {p.symbol for p in self.ex.get_positions()}
        closed = []
        for rec in self.store.signals_with_status(SignalStatus.OPEN):
            if rec["symbol"] in open_syms:
                continue
            closed.append(self.finalize(rec))
        return closed

    def finalize(self, rec: Dict) -> Dict:
        sid, sym, plan = rec["signal_id"], rec["symbol"], rec["plan"]
        fills = self.ex.get_user_trades(sym, plan["opened_ms"])      # posición one-way: todos los fills desde la apertura
        fees = sum(float(f.fee) for f in fills)
        pnl_gross = sum(float(f.realized_pnl) for f in fills)
        net = pnl_gross - fees
        reason, exit_price = "UNKNOWN_EXIT", None
        for role, name in (("S", "STOP_LOSS"), ("T", "TAKE_PROFIT")):
            o = self.ex.get_order(sym, client_id(sid, role), True)
            if o is not None and o.status in ("TRIGGERED", "FINISHED", "FILLED"):
                reason = name
                exit_price = str(o.trigger_price) if o.trigger_price else None
        for role in ("S", "T"):                              # cancelar la pata sobrante (OCO manual)
            try:
                self.ex.cancel_order(sym, client_id(sid, role), True)
            except ConnectorError:
                pass
        result = {"net_pnl": net, "gross_pnl": pnl_gross, "fees": fees, "exit_reason": reason, "exit_price": exit_price,
                  "risk_est": plan["est_risk"], "r_multiple": net / plan["est_risk"] if plan["est_risk"] else None}
        self.store.set_status(sid, SignalStatus.CLOSED, result=result)
        self.store.append("POSITION_CLOSED", symbol=sym, signal_id=sid, **result)
        self.risk.record_close(sym, net, self._clock())
        self.store.put("risk", self.risk.snapshot())
        return {"signal_id": sid, "symbol": sym, **result}
