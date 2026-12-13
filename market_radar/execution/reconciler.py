"""Reconciliación de posiciones tras reinicios o desconexiones. Nunca abre posiciones; solo protege, cierra registros o alerta."""
from __future__ import annotations

from decimal import Decimal
from typing import Dict, List

from ..connectors.binance.errors import ConnectorError
from ..persistence.store import AuditStore, SignalStatus
from .adapter import ExchangeAdapter, OrderOutcomeUnknown
from .order_manager import PREFIX, OrderManager, client_id


class Reconciler:
    def __init__(self, adapter: ExchangeAdapter, store: AuditStore, om: OrderManager):
        self.ex, self.store, self.om = adapter, store, om
        self.orphans: set = set()

    def _incomplete(self, rep, why: str) -> Dict[str, List[str]]:
        """No se pudo leer el estado real: no se asume nada, se bloquean las entradas y queda una alerta persistente."""
        self.om.reconcile_block = why
        self.store.raise_alert("reconcile", f"reconciliación incompleta: {why}; entradas bloqueadas", self.om._clock())
        self.store.append("RECONCILE_INCOMPLETE", reason=why)
        rep["incomplete"].append(why)
        self.store.put("risk", self.om.risk.snapshot())
        return rep

    def reconcile(self) -> Dict[str, List[str]]:
        rep: Dict[str, List[str]] = {"protected": [], "closed": [], "failed": [], "orphans": [], "cancelled_orders": [],
                                     "unresolved": [], "incomplete": [], "triggered_pending": []}
        # restaurar el estado de riesgo persistido (antes de cualquier decisión)
        saved = self.store.get("risk")
        if saved:
            self.om.risk.restore(saved)
        rep["failed"].extend(self.om.interrupted_entries_to_unresolved())
        # entradas con resultado ambiguo (incluidas las interrumpidas por el reinicio): resolver contra el exchange
        resolved = self.om.resolve_unresolved()
        for sid, r in resolved.items():
            if r == "OPEN":
                rep["protected"].append(sid)
            elif r != "UNRESOLVED":
                rep["failed"].append(sid)
        try:
            positions = {p.symbol: p for p in self.ex.get_positions()}
            open_orders = self.ex.get_open_orders()
        except (ConnectorError, OrderOutcomeUnknown) as e:
            return self._incomplete(rep, f"lectura de posiciones/órdenes fallida: {type(e).__name__}")
        self.om.reconcile_block = None
        self.store.clear_alert("reconcile")
        live_cids = {o.client_id for o in open_orders}
        # la exposición abierta se reconstruye SIEMPRE desde la verdad del exchange
        self.om.risk.s.open_symbols = {s: float(abs(p.qty) * p.entry_price) for s, p in positions.items()}
        for r in self.store.signals_with_status(SignalStatus.ENTRY_UNRESOLVED):        # la reserva persiste mientras no se resuelva
            self.om.risk.s.open_symbols.setdefault(r["symbol"], float(r["plan"]["notional"]))
            rep["unresolved"].append(r["signal_id"])

        # 2) posiciones OPEN según el almacén (las recién protegidas ya están completas)
        handled = set(rep["protected"])
        for rec in self.store.signals_with_status(SignalStatus.OPEN):
            sid, sym, plan = rec["signal_id"], rec["symbol"], rec["plan"]
            if sid in handled:
                continue
            if sym not in positions:
                self.om.finalize(rec)
                rep["closed"].append(sid)
                continue
            pos, long = positions[sym], rec["direction"] == "LONG"
            if (pos.qty > 0) != long:                  # contradicción: la posición real no es la que el registro describe
                self.orphans.add(sym)
                self.store.append("RECONCILE_POSITION_CONTRADICTION", symbol=sym, signal_id=sid, recorded=rec["direction"],
                                  exchange_qty=str(pos.qty))
                self.store.raise_alert(f"orphan:{sym}", f"{sym}: la posición del exchange contradice la señal {sid}; sin SL/TP", self.om._clock())
                rep["orphans"].append(sym)
                continue
            qty = min(abs(pos.qty), Decimal(plan["qty"]))      # solo se protege lo que el bot demostró abrir
            if abs(pos.qty) > Decimal(plan["qty"]):
                self.store.append("RECONCILE_EXCESS_POSITION", symbol=sym, signal_id=sid, exchange_qty=str(pos.qty), owned_qty=str(qty))
                self.store.raise_alert(f"excess:{sym}", f"{sym}: cantidad en exchange mayor que la abierta por el bot", self.om._clock())
            side = "SELL" if long else "BUY"
            fixed, dead = False, False
            for role, typ, key in (("S", "STOP_MARKET", "stop"), ("T", "TAKE_PROFIT_MARKET", "tp")):
                cid = client_id(sid, role)
                if cid in live_cids or (role == "T" and plan.get("tp_missing_accepted")):
                    continue
                st, ev = self.om.algo_resolution(sym, cid)
                if st == "LIVE":
                    continue
                if st in ("FIRED_EXECUTED", "FIRED_PENDING", "FIRED_FAILED", "UNPROVEN"):
                    # disparada (o no demostrable) con la posición abierta: no se duplica la protección ni se declara protegida
                    self.store.append("RECONCILE_TRIGGERED_POSITION_OPEN", symbol=sym, signal_id=sid, order_id=cid, state=st, **ev)
                    self.store.raise_alert(f"triggered:{sid}", f"{sym}: orden {cid} {st} y la posición sigue abierta", self.om._clock())
                    rep["triggered_pending"].append(sid)
                    if st == "UNPROVEN":                  # no se puede demostrar el estado: bloqueo de entradas hasta verificarlo
                        self._incomplete(rep, f"estado Algo no demostrable para {cid}")
                    elif st == "FIRED_FAILED" and role == "S":     # el stop se disparó pero su orden no se ejecutó: sin protección
                        self.om._emergency_close(sid, sym, rec["direction"], abs(pos.qty), "STOP_TRIGGER_ORDER_FAILED", plan)
                        rep["failed"].append(sid)
                        dead = True
                        break
                    continue
                fixed = True                              # ABSENT o ERROR: colocar es idempotente (-4116 si ya existe)
                if not self.om._place_cond(sym, side, typ, Decimal(plan[key]), qty, cid, sid):
                    if role == "S":
                        self.om._emergency_close(sid, sym, rec["direction"], abs(pos.qty), "RECONCILE_STOP_MISSING", plan)
                        rep["failed"].append(sid)
                        dead = True
                        break
            if dead:
                continue
            if fixed:
                self.store.append("RECONCILE_PROTECTION_RESTORED", symbol=sym, signal_id=sid)
                rep["protected"].append(sid)

        # 3) posiciones sin registro => huérfanas: se bloquean nuevas entradas en el símbolo, NO se tocan
        known = {r["symbol"] for r in self.store.signals_with_status(SignalStatus.OPEN)}
        for sym in positions:
            if sym not in known:
                self.orphans.add(sym)
                self.store.append("RECONCILE_ORPHAN_POSITION", symbol=sym, qty=str(positions[sym].qty))
                rep["orphans"].append(sym)

        # 4) órdenes nuestras sin posición que proteger
        for o in open_orders:
            if o.client_id.startswith(PREFIX) and o.symbol not in positions:
                try:
                    if self.ex.cancel_order(o.symbol, o.client_id, o.is_algo):
                        self.store.append("RECONCILE_ORDER_CANCELLED", symbol=o.symbol, order_id=o.client_id)
                        rep["cancelled_orders"].append(o.client_id)
                except (ConnectorError, OrderOutcomeUnknown):
                    rep["failed"].append(o.client_id)
        self.store.put("risk", self.om.risk.snapshot())
        self.store.append("RECONCILE_DONE", **{k: v for k, v in rep.items()})
        return rep
