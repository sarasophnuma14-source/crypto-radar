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
from .adapter import ALGO_ACTIVE, ALGO_DEAD, ALGO_FIRED, ExchangeAdapter, OrderInfo, OrderOutcomeUnknown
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
        self.reconcile_block: Optional[str] = None      # lo fija el Reconciler si no pudo verificar el estado real del exchange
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
        if self.reconcile_block:
            return self._reject(sig, Rejection("STATE_NOT_VERIFIED", self.reconcile_block), "BLOCKED")
        if sym in self.unresolved_symbols():
            return self._reject(sig, Rejection("SYMBOL_BLOCKED_UNRESOLVED_ENTRY", sym))
        try:
            inst = self._inst(sym)
            if inst is None or not inst.is_trading or not inst.rules_complete:
                return self._reject(sig, Rejection("INSTRUMENT_RULES_UNAVAILABLE", sym))
            positions = self.ex.get_positions()
            if any(p.symbol == sym for p in positions) or self.ex.get_open_orders(sym):
                return self._reject(sig, Rejection("EXISTING_POSITION_OR_ORDERS", sym))
            bal = self.ex.get_balance()
            equity, avail = float(bal.available), float(bal.available)
            plan = build_plan(sym, sig.direction, entry_ref, sig.stop_price, equity, inst, self.risk.p)
            if isinstance(plan, Rejection):
                return self._reject(sig, plan)
            unrealized = [None if p.unrealized is None else float(p.unrealized) for p in positions]
            exch_notional = float(sum((abs(p.qty) * p.entry_price for p in positions), Decimal(0)))
            rej = self.risk.check_entry(plan, equity, avail, self._clock(), unrealized, exch_notional)
            self.store.put("risk", self.risk.snapshot())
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
                return self._unresolved(sig, pd, "ENTRY_OUTCOME_UNKNOWN")      # NO es FAILED: la orden pudo ejecutarse
        except (BinanceAPIError, ConnectorError) as e:
            self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "ENTRY_REJECTED", "detail": str(e)})
            self.store.append("ENTRY_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason=str(e))
            return ExecResult("FAILED", "ENTRY_REJECTED")
        o = self._await_fill(sym, cid, o)
        if o.executed_qty <= 0:
            if o.status in ("CANCELED", "EXPIRED", "REJECTED"):
                self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "NOT_FILLED"})
                self.store.append("ENTRY_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason="sin ejecución")
                return ExecResult("FAILED", "NOT_FILLED")
            return self._unresolved(sig, pd, "ENTRY_STATE_UNCONFIRMED")         # el exchange no confirmó un estado final
        pos_qty = self._position_qty(sym, d)
        if pos_qty is None:
            # la respuesta de la orden no basta: sin posición real visible no se protege ni se da por abierta
            return self._unresolved(sig, pd, "FILL_UNVERIFIED")
        fill = o.avg_price if o.avg_price > 0 else plan.entry_ref
        pd.update(fill_price=str(fill), filled_qty=str(pos_qty), entry_order=cid,
                  slippage=float((fill - plan.entry_ref) * pos_qty * (1 if d == "LONG" else -1)))
        self.store.append("ENTRY_FILLED", symbol=sym, direction=d, signal_id=sid, order_id=cid, price=str(fill),
                          qty=str(pos_qty), slippage=pd["slippage"])
        return self._protect(sig.signal_id, sym, d, pos_qty, fill, Decimal(pd["stop"]), inst, pd)

    # ------------------------------------------------- resultado ambiguo de la entrada
    def unresolved_symbols(self) -> set:
        return {r["symbol"] for r in self.store.signals_with_status(SignalStatus.ENTRY_UNRESOLVED)}

    def _unresolved(self, sig: Signal, pd: Dict, why: str) -> ExecResult:
        """Mantiene la reserva del signal_id, reserva exposición, bloquea el símbolo y deja una alerta persistente.
        Jamás reenvía: la resolución se hace consultando clientOrderId, órdenes, posiciones y fills."""
        sid, sym = sig.signal_id, sig.symbol
        self.store.set_status(sid, SignalStatus.ENTRY_UNRESOLVED, plan=pd, result={"reason": why})
        self.risk.record_open(sym, float(pd["notional"]))
        self.store.put("risk", self.risk.snapshot())
        self.store.append("ENTRY_OUTCOME_UNRESOLVED", symbol=sym, direction=sig.direction, signal_id=sid,
                          order_id=client_id(sid, "E"), reason=why)
        self.store.raise_alert(sid, f"{sym}: resultado de la entrada sin resolver ({why}); símbolo bloqueado", self._clock())
        return ExecResult("PENDING", why)

    def interrupted_entries_to_unresolved(self) -> List[str]:
        """Tras un reinicio, una entrada ENTRY_SENT pudo ejecutarse aunque no haya respuesta: pasa a ENTRY_UNRESOLVED
        (reserva + alerta) y se resuelve con evidencia; nunca se da por no ejecutada. CLAIMED = jamás se envió: se descarta."""
        abandoned = []
        for rec in self.store.signals_with_status(SignalStatus.CLAIMED):
            self.store.set_status(rec["signal_id"], SignalStatus.FAILED, result={"reason": "INTERRUPTED_BEFORE_SEND"})
            self.store.append("RECONCILE_ENTRY_ABANDONED", symbol=rec["symbol"], signal_id=rec["signal_id"],
                              reason="reclamada pero nunca enviada (ENTRY_SENT se persiste antes de enviar)")
            abandoned.append(rec["signal_id"])
        for rec in self.store.signals_with_status(SignalStatus.ENTRY_SENT):
            sid, sym, plan = rec["signal_id"], rec["symbol"], rec["plan"]
            self.store.set_status(sid, SignalStatus.ENTRY_UNRESOLVED, plan=plan, result={"reason": "RESTART_DURING_ENTRY"})
            self.risk.record_open(sym, float(plan["notional"]))
            self.store.append("ENTRY_OUTCOME_UNRESOLVED", symbol=sym, direction=rec["direction"], signal_id=sid,
                              order_id=client_id(sid, "E"), reason="RESTART_DURING_ENTRY")
            self.store.raise_alert(sid, f"{sym}: reinicio durante el envío de la entrada; resultado sin resolver", self._clock())
        return abandoned

    def resolve_unresolved(self) -> Dict[str, str]:
        return {r["signal_id"]: self._resolve_entry(r) for r in self.store.signals_with_status(SignalStatus.ENTRY_UNRESOLVED)}

    def _settle(self, sid: str, sym: str, status: SignalStatus, reason: str) -> str:
        self.store.set_status(sid, status, result={"reason": reason})
        self.store.append("ENTRY_UNRESOLVED_SETTLED", symbol=sym, signal_id=sid, reason=reason)
        self.risk.release(sym)
        self.store.put("risk", self.risk.snapshot())
        self.store.clear_alert(sid)
        return reason

    def _resolve_entry(self, rec: Dict) -> str:
        sid, sym, d, plan = rec["signal_id"], rec["symbol"], rec["direction"], rec["plan"]
        cid, long = client_id(sid, "E"), rec["direction"] == "LONG"
        try:
            o = self.ex.get_order(sym, cid)
            if o is None or o.status in ("NEW", "PARTIALLY_FILLED"):
                self.ex.cancel_order(sym, cid)               # idempotente: la orden ambigua no puede quedar viva (False si no existe)
                o = self.ex.get_order(sym, cid) or o
                if o is not None and o.status in ("NEW", "PARTIALLY_FILLED"):
                    return "UNRESOLVED"
            pos = next((p for p in self.ex.get_positions() if p.symbol == sym and p.qty != 0), None)
            fills = [f for f in self.ex.get_user_trades(sym, int(plan["opened_ms"])) if f.client_id == cid]
        except (ConnectorError, OrderOutcomeUnknown) as e:
            self.store.append("ENTRY_RESOLVE_ERROR", symbol=sym, signal_id=sid, reason=f"{type(e).__name__}: {e}")
            return "UNRESOLVED"                                                   # sin datos fiables: sigue bloqueado
        pos_ok = pos is not None and (pos.qty > 0) == long
        fill_qty = sum((f.qty for f in fills), Decimal(0))
        executed = max(o.executed_qty if o is not None else Decimal(0), fill_qty)
        if executed > 0:
            # Propiedad demostrada SOLO por clientOrderId (orden o fills). Una posición sin esa evidencia nunca se adopta.
            if not pos_ok:
                return "UNRESOLVED"        # hubo ejecución pero no hay posición compatible: requiere revisión manual
            own = min(abs(pos.qty), executed)
            px = o.avg_price if o is not None and o.avg_price > 0 else (
                sum((f.price * f.qty for f in fills), Decimal(0)) / fill_qty if fills else pos.entry_price)
            self.store.append("ENTRY_RECOVERED", symbol=sym, signal_id=sid, order_id=cid, price=str(px), qty=str(own))
            plan.update(fill_price=str(px), filled_qty=str(own), entry_order=cid,
                        slippage=float((px - Decimal(plan["entry_ref"])) * own * (1 if long else -1)))
            res = self._protect(sid, sym, d, own, px, Decimal(plan["stop"]), self._inst(sym), plan)
            if res.status != "OPEN":
                self.risk.release(sym)
            self.store.clear_alert(sid)
            return res.status
        if o is not None and o.status in ("CANCELED", "EXPIRED", "REJECTED"):
            return self._settle(sid, sym, SignalStatus.FAILED, "NOT_FILLED")
        if pos is not None:                # posición sin evidencia de propiedad: huérfana; ni se adopta ni se protege
            self.store.append("ORPHAN_POSITION_DETECTED", symbol=sym, signal_id=sid, qty=str(pos.qty),
                              reason="posición sin orden ni fills con el clientOrderId de la señal")
            self.store.raise_alert(f"orphan:{sym}", f"posición de propiedad desconocida en {sym}; señal {sid} sigue ENTRY_UNRESOLVED",
                                   self._clock())
            return "UNRESOLVED"
        if o is None and not fills and self._clock() - int(plan["opened_ms"]) >= self.risk.p.unresolved_grace_ms:
            return self._settle(sid, sym, SignalStatus.FAILED, "ENTRY_NEVER_REACHED_EXCHANGE")
        return "UNRESOLVED"

    def mark_resolved_manually(self, signal_id: str, note: str) -> None:
        """Cierre manual de una entrada ambigua tras revisión humana en Binance. Queda registrado en la auditoría."""
        rec = self.store.get_signal(signal_id)
        if rec is None or rec["status"] is not SignalStatus.ENTRY_UNRESOLVED:
            raise ValueError("la señal no está en ENTRY_UNRESOLVED")
        self._settle(signal_id, rec["symbol"], SignalStatus.FAILED, f"MANUAL_RESOLUTION: {note}")

    def _position_gone(self, sym: str, d: str) -> Optional[bool]:
        """True solo si el exchange confirma que ya no hay posición en esa dirección; None si no se pudo consultar."""
        seen = None
        for _ in range(self._poll):
            try:
                seen = any(p.symbol == sym and p.qty != 0 and (p.qty > 0) == (d == "LONG") for p in self.ex.get_positions())
            except ConnectorError:
                seen = None
            if seen is False:
                return True
            self._sleep(0.2)
        return None if seen is None else False

    def _position_qty(self, sym: str, d: str) -> Optional[Decimal]:
        for _ in range(self._poll):
            try:
                for p in self.ex.get_positions():
                    if p.symbol == sym and p.qty != 0 and (p.qty > 0) == (d == "LONG"):
                        return abs(p.qty)
            except ConnectorError:
                pass
            self._sleep(0.2)
        return None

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
        verified = self._verify_fill_risk(sid, sym, d, qty, fill, stop, inst, pd)
        if verified is None:
            return ExecResult("FAILED", "RISK_EXCEEDED_AFTER_FILL")
        qty = verified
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

    def _verify_fill_risk(self, sid: str, sym: str, d: str, qty: Decimal, fill: Decimal, stop: Decimal, inst: Instrument,
                          pd: Dict) -> Optional[Decimal]:
        """Recalcula el riesgo con el fill REAL (precio y cantidad), el stop real, comisiones y slippage de salida.
        Si supera el presupuesto: reduce la posición con una orden reduce-only o la cierra. El stop NUNCA se ensancha.
        Devuelve la cantidad a proteger, o None si la posición fue cerrada."""
        long, p = d == "LONG", self.risk.p
        slip, fee = Decimal(str(p.slippage_bps / 1e4)), Decimal(str(p.taker_fee_bps / 1e4))
        s_eff = stop * (Decimal(1) - slip) if long else stop * (Decimal(1) + slip)
        unit = abs(fill - s_eff) + fee * (fill + s_eff)           # el slippage de entrada ya está dentro de `fill`
        budget = Decimal(str(pd["risk_budget"]))
        actual = qty * unit
        pd.update(risk_predicted=pd["est_risk"], risk_recalculated=float(actual))
        self.store.append("RISK_RECALCULATED", symbol=sym, signal_id=sid, predicted=pd["est_risk"], recalculated=float(actual),
                          budget=pd["risk_budget"], fill_price=str(fill), qty=str(qty), stop=str(stop))
        if actual <= budget * Decimal("1.000000001"):
            return qty
        q_ok = round_down(budget / unit, inst.step_size) if unit > 0 else Decimal(0)
        if q_ok >= inst.min_qty and q_ok * fill >= inst.min_notional and q_ok < qty:
            rid = client_id(sid, "R")
            try:
                self.ex.place_market(sym, _side(d, False), qty - q_ok, rid, reduce_only=True)
            except (ConnectorError, OrderOutcomeUnknown) as e:
                self.store.append("RISK_REDUCE_FAILED", symbol=sym, signal_id=sid, order_id=rid, reason=str(e))
            left = self._position_qty(sym, d)                       # se comprueba el estado real, no la respuesta
            if left is not None and left <= q_ok:
                pd.update(risk_reduced_qty=str(left), risk_recalculated_after=float(left * unit))
                self.store.append("RISK_REDUCED", symbol=sym, signal_id=sid, order_id=rid, qty_before=str(qty), qty_after=str(left),
                                  recalculated=float(left * unit), budget=pd["risk_budget"])
                return left
            qty = left if left is not None else qty
        self.store.append("RISK_EXCEEDED_AFTER_FILL", symbol=sym, signal_id=sid, recalculated=float(actual), budget=pd["risk_budget"])
        self._emergency_close(sid, sym, d, qty, "RISK_EXCEEDED_AFTER_FILL", pd)
        return None

    def algo_resolution(self, sym: str, cid: str):
        """Estado demostrable de una orden condicional (clientAlgoId) y la evidencia de sus identificadores.
        LIVE | ABSENT | FIRED_EXECUTED | FIRED_PENDING | FIRED_FAILED | UNPROVEN | ERROR.
        Una orden Algo disparada solo se da por ejecutada si la orden NORMAL asociada (actualOrderId, consultada por orderId y no
        por clientId) existe, pertenece al símbolo y está FILLED. algoId y actualOrderId no se tratan como equivalentes."""
        ev: Dict = {"client_algo_id": cid}
        try:
            o = self.ex.get_order(sym, cid, True)
        except (ConnectorError, OrderOutcomeUnknown):
            return "ERROR", ev
        if o is None:
            return "ABSENT", ev
        ev.update(algo_id=o.order_id, algo_status=o.status, actual_order_id=o.actual_order_id)
        if o.status in ALGO_DEAD:
            return "ABSENT", ev
        if o.status in ALGO_ACTIVE:
            return "LIVE", ev
        if o.status not in ALGO_FIRED:
            return "UNPROVEN", ev                      # incluye UNKNOWN (algoStatus ausente) y valores no documentados
        if not o.actual_order_id:
            return ("FIRED_PENDING" if o.status == "TRIGGERING" else "UNPROVEN"), ev
        try:
            a = self.ex.get_order_by_id(sym, o.actual_order_id)
        except (ConnectorError, OrderOutcomeUnknown):
            return "UNPROVEN", ev
        if a is None or a.symbol != sym or a.order_id != o.actual_order_id:
            return "UNPROVEN", ev
        ev.update(actual_status=a.status, actual_executed_qty=str(a.executed_qty))
        if a.status == "FILLED":
            return "FIRED_EXECUTED", ev
        if a.status in ("NEW", "PARTIALLY_FILLED"):
            return "FIRED_PENDING", ev
        if a.status in ("CANCELED", "EXPIRED", "REJECTED"):
            return "FIRED_FAILED", ev
        return "UNPROVEN", ev

    def _place_cond(self, sym, side, typ, price, qty, cid, sid) -> bool:
        for attempt in range(2):
            try:
                self.ex.place_conditional(sym, side, typ, price, qty, cid)
                o = self._resolve(sym, cid, True)                # la respuesta de envío no basta: se consulta el estado real
                if o is not None and o.status == "NEW":
                    self.store.append("PROTECTIVE_PLACED", symbol=sym, signal_id=sid, order_id=cid, kind=typ, price=str(price))
                    return True
                self.store.append("PROTECTIVE_UNVERIFIED", symbol=sym, signal_id=sid, order_id=cid, kind=typ,
                                  reason=f"estado consultado: {o.status if o else 'no visible'}")
            except OrderOutcomeUnknown:
                o = self._resolve(sym, cid, True)
                if o is not None and o.status == "NEW":
                    self.store.append("PROTECTIVE_PLACED", symbol=sym, signal_id=sid, order_id=cid, kind=typ, price=str(price))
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
        failure = None
        try:
            self.ex.place_market(sym, _side(d, False), qty, cid, reduce_only=True)
        except (ConnectorError, OrderOutcomeUnknown) as e:
            failure = f"{type(e).__name__}: {e}"
        if failure is None and self._position_gone(sym, d) is not True:
            failure = "cierre no confirmado: la posición sigue abierta o no se pudo consultar"
        if failure is None:
            self.store.append("EMERGENCY_CLOSE", symbol=sym, signal_id=sid, order_id=cid, reason=why)
        else:
            self.store.append("EMERGENCY_CLOSE_FAILED", symbol=sym, signal_id=sid, order_id=cid, reason=f"{why}: {failure}")
            self.risk.s.manual_halt = True            # posición posiblemente desprotegida: detener nuevas entradas
            self.store.put("risk", self.risk.snapshot())        # el halt debe sobrevivir a un reinicio
            self.store.raise_alert(f"halt:{sym}", f"{sym}: cierre de emergencia fallido ({why}); entradas detenidas", self._clock())
        self.store.set_status(sid, SignalStatus.FAILED, plan=pd, result={"reason": why})
        return ExecResult("FAILED", why)

    # ---------------------------------------------------------------- cierres
    def sync_closed(self) -> List[Dict]:
        """Detecta posiciones OPEN que ya no existen en el exchange y registra resultado neto de comisiones."""
        self.resolve_unresolved()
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
        reason, exit_price, evidence = "UNKNOWN_EXIT", None, {}
        for role, name in (("S", "STOP_LOSS"), ("T", "TAKE_PROFIT")):
            st, ev = self.algo_resolution(sym, client_id(sid, role))
            if st in ("FIRED_EXECUTED", "FIRED_PENDING", "FIRED_FAILED", "UNPROVEN") and ev.get("algo_status") in ALGO_FIRED:
                reason = name
                o = self.ex.get_order(sym, client_id(sid, role), True)
                exit_price = str(o.trigger_price) if o is not None and o.trigger_price else None
                evidence = dict(ev)
                if ev.get("actual_order_id"):          # fills de la orden normal disparada, por orderId (no por símbolo)
                    try:
                        own = self.ex.get_user_trades(sym, plan["opened_ms"], ev["actual_order_id"])
                        evidence["exit_fills_by_order_id"] = len(own)
                        evidence["exit_attribution"] = "ORDER_ID_VERIFIED" if st == "FIRED_EXECUTED" and own else "UNVERIFIED"
                    except (ConnectorError, OrderOutcomeUnknown):
                        evidence["exit_attribution"] = "UNVERIFIED"
                else:
                    evidence["exit_attribution"] = "UNVERIFIED"
        for role in ("S", "T"):                              # cancelar la pata sobrante (OCO manual)
            try:
                self.ex.cancel_order(sym, client_id(sid, role), True)
            except ConnectorError:
                pass
        result = {"net_pnl": net, "gross_pnl": pnl_gross, "fees": fees, "exit_reason": reason, "exit_price": exit_price,
                  "risk_est": plan["est_risk"], "r_multiple": net / plan["est_risk"] if plan["est_risk"] else None,
                  "exit_evidence": evidence}
        self.store.set_status(sid, SignalStatus.CLOSED, result=result)
        self.store.append("POSITION_CLOSED", symbol=sym, signal_id=sid, **result)
        self.risk.record_close(sym, net, self._clock())
        self.store.put("risk", self.risk.snapshot())
        return {"signal_id": sid, "symbol": sym, **result}
