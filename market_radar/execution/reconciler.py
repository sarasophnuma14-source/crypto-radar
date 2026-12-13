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

    def reconcile(self) -> Dict[str, List[str]]:
        rep: Dict[str, List[str]] = {"protected": [], "closed": [], "failed": [], "orphans": [], "cancelled_orders": [], "unresolved": []}
        # restaurar el estado de riesgo persistido (antes de cualquier decisión)
        saved = self.store.get("risk")
        if saved:
            self.om.risk.restore(saved)
        # entradas con resultado ambiguo: resolver contra el exchange ANTES de leer el estado
        resolved = self.om.resolve_unresolved()
        positions = {p.symbol: p for p in self.ex.get_positions()}
        open_orders = self.ex.get_open_orders()
        live_cids = {o.client_id for o in open_orders}
        # la exposición abierta se reconstruye SIEMPRE desde la verdad del exchange
        self.om.risk.s.open_symbols = {s: float(abs(p.qty) * p.entry_price) for s, p in positions.items()}
        for r in self.store.signals_with_status(SignalStatus.ENTRY_UNRESOLVED):        # la reserva persiste mientras no se resuelva
            self.om.risk.s.open_symbols.setdefault(r["symbol"], float(r["plan"]["notional"]))
            rep["unresolved"].append(r["signal_id"])

        # 1) entradas interrumpidas: ENTRY_SENT / CLAIMED
        for rec in self.store.signals_with_status(SignalStatus.ENTRY_SENT, SignalStatus.CLAIMED):
            sid, sym, plan = rec["signal_id"], rec["symbol"], rec["plan"]
            o = None
            if rec["status"] is SignalStatus.ENTRY_SENT:
                o = self.ex.get_order(sym, client_id(sid, "E"))
            if o is not None and o.executed_qty > 0 and sym in positions:
                fill = o.avg_price if o.avg_price > 0 else Decimal(plan["entry_ref"])
                plan.update(fill_price=str(fill), filled_qty=str(o.executed_qty))
                inst = self.om._inst(sym)
                res = self.om._protect(sid, sym, rec["direction"], abs(positions[sym].qty), fill, Decimal(plan["stop"]), inst, plan)
                (rep["protected"] if res.status == "OPEN" else rep["failed"]).append(sid)
            else:
                self.store.set_status(sid, SignalStatus.FAILED, result={"reason": "INTERRUPTED_BEFORE_FILL"})
                self.store.append("RECONCILE_ENTRY_ABANDONED", symbol=sym, signal_id=sid)
                rep["failed"].append(sid)

        # 2) posiciones OPEN según el almacén (las recién protegidas en el paso 1 ya están completas)
        handled = set(rep["protected"])
        live_cids = {o.client_id for o in self.ex.get_open_orders()}
        for rec in self.store.signals_with_status(SignalStatus.OPEN):
            sid, sym, plan = rec["signal_id"], rec["symbol"], rec["plan"]
            if sid in handled:
                continue
            if sym not in positions:
                self.om.finalize(rec)
                rep["closed"].append(sid)
                continue
            qty = abs(positions[sym].qty)
            long = rec["direction"] == "LONG"
            side = "SELL" if long else "BUY"
            fixed = False
            if client_id(sid, "S") not in live_cids:
                fixed = True
                if not self.om._place_cond(sym, side, "STOP_MARKET", Decimal(plan["stop"]), qty, client_id(sid, "S"), sid):
                    self.om._emergency_close(sid, sym, rec["direction"], qty, "RECONCILE_STOP_MISSING", plan)
                    rep["failed"].append(sid)
                    continue
            if client_id(sid, "T") not in live_cids and not plan.get("tp_missing_accepted"):
                fixed = True
                self.om._place_cond(sym, side, "TAKE_PROFIT_MARKET", Decimal(plan["tp"]), qty, client_id(sid, "T"), sid)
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
