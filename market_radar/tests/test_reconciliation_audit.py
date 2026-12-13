"""Auditoría de reconciliación: reinicios, propiedad de posiciones, protección verificable y bloqueo ante estados ambiguos."""
import os
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from market_radar.connectors.binance.errors import TransportError
from market_radar.execution import adapter as adapter_mod
from market_radar.execution.order_manager import client_id
from market_radar.persistence import SignalStatus
from market_radar.tests.test_execution import sig
from market_radar.tests.test_execution_audit import NOW, SID, Env

ROOT = Path(__file__).resolve().parents[2]


class Crash(Exception):
    pass


def crash_after_send(e, executes=True):
    """Simula la muerte del proceso justo después de enviar la entrada (ENTRY_SENT persistido, respuesta perdida)."""
    real = e.ex.place_market

    def boom(*a, **k):
        if executes:
            real(*a, **k)
        raise Crash()
    e.ex.place_market = boom
    try:
        e.om.submit(sig(), 50_000.0)
    except Crash:
        pass
    e.ex.place_market = real


def new_env():
    path = os.path.join(tempfile.mkdtemp(), "s.sqlite3")
    return Env(path), path


def cond_orders(e):
    return sorted(o.client_id for o in e.ex.get_open_orders() if o.is_algo)


class RestartScenarios(unittest.TestCase):
    def test_restart_with_position_and_protection_places_nothing_new(self):
        e, path = new_env()
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "OPEN")
        e.restart(path)
        calls = len(e.ex.calls)
        rep = e.rec.reconcile()
        self.assertEqual((rep["protected"], rep["orphans"], rep["failed"]), ([], [], []))
        self.assertEqual(len(e.ex.calls), calls)                              # ni una escritura nueva
        self.assertEqual(len(cond_orders(e)), 2)

    def test_restart_with_position_and_missing_stop_restores_verified_stop(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        e.ex.cancel_order("BTCUSDT", client_id(SID, "S"), True)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["protected"], [SID])
        self.assertIn(client_id(SID, "S"), cond_orders(e))
        self.assertEqual(e.ex.calls.count("market"), 1)

    def test_restart_with_missing_stop_that_cannot_be_placed_closes_and_confirms(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        e.ex.cancel_order("BTCUSDT", client_id(SID, "S"), True)
        e.restart(path)
        e.ex.fail_conditional = True
        rep = e.rec.reconcile()
        self.assertEqual(rep["failed"], [SID])
        self.assertEqual(e.ex.get_positions(), [])                            # cierre de emergencia confirmado
        self.assertFalse(e.risk.s.manual_halt)

    def test_conditional_orders_without_position_are_cancelled(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        e.ex.place_market("BTCUSDT", "SELL", D(e.ex.get_positions()[0].qty), "manual-close", reduce_only=True)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["closed"], [SID])
        self.assertEqual(cond_orders(e), [])

    def test_entry_executed_with_lost_response_is_recovered_without_second_entry(self):
        e, path = new_env()
        crash_after_send(e, executes=True)
        self.assertEqual(e.status(), SignalStatus.ENTRY_SENT)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["protected"], [SID])
        self.assertEqual(e.status(), SignalStatus.OPEN)
        self.assertEqual(len(cond_orders(e)), 2)
        self.assertEqual(e.ex.calls.count("market"), 1)
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "DUPLICATE")
        self.assertEqual(e.ex.calls.count("market"), 1)

    def test_entry_sent_not_visible_after_restart_is_never_assumed_unexecuted(self):
        # defecto anterior: ENTRY_SENT sin orden visible se marcaba FAILED (INTERRUPTED_BEFORE_FILL) en el acto
        e, path = new_env()
        crash_after_send(e, executes=False)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["unresolved"], [SID])
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertIn(SID, e.store.active_alerts())
        self.assertIn("BTCUSDT", e.risk.s.open_symbols)
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        self.assertEqual(e.ex.calls.count("market"), 0)                       # jamás se reenvía

    def test_restart_with_position_but_entry_not_visible_does_not_abandon_or_adopt(self):
        # defecto anterior: la posición quedaba huérfana tras marcar la señal como FAILED
        e, path = new_env()
        crash_after_send(e, executes=True)
        e.restart(path)
        e.ex.hide_order_queries = 50
        e.ex.get_user_trades = lambda s, t: []
        rep = e.rec.reconcile()
        self.assertEqual(rep["protected"], [])
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertEqual(cond_orders(e), [])                                  # sin SL/TP sobre propiedad no demostrada
        self.assertIn("BTCUSDT", rep["orphans"])

    def test_partial_fill_cancels_remainder_and_protects_only_filled_quantity(self):
        e, path = new_env()
        e.ex.partial_fraction = D("0.4")
        crash_after_send(e, executes=True)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["protected"], [SID])
        pos = e.ex.get_positions()[0]
        for o in e.ex.get_open_orders():
            self.assertEqual(o.qty, abs(pos.qty))
        self.assertEqual(e.ex.orders[client_id(SID, "E")].status, "CANCELED")  # el resto vivo de la entrada se cancela

    def test_cancelled_while_query_unavailable_stays_unresolved_then_settles(self):
        e, path = new_env()
        crash_after_send(e, executes=False)
        e.restart(path)
        e.now += 10 * e.params.unresolved_grace_ms
        e.ex.order_query_error = TransportError("sin red")
        self.assertEqual(e.rec.reconcile()["unresolved"], [SID])
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)           # no se asume "no ejecutada"
        e.ex.order_query_error = None
        e.rec.reconcile()
        self.assertEqual(e.status(), SignalStatus.FAILED)
        self.assertEqual(e.ex.calls.count("market"), 0)


class OwnershipAndContradictions(unittest.TestCase):
    def test_orphan_position_is_reported_and_never_protected(self):
        e, _ = new_env()
        e.ex.place_market("BTCUSDT", "BUY", D("0.01"), "manual")
        rep = e.rec.reconcile()
        self.assertEqual(rep["orphans"], ["BTCUSDT"])
        self.assertEqual(cond_orders(e), [])
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "EXISTING_POSITION_OR_ORDERS")

    def test_exchange_position_contradicting_open_signal_gets_no_orders(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        q = e.ex.get_positions()[0].qty
        for c in cond_orders(e):
            e.ex.cancel_order("BTCUSDT", c, True)
        e.ex.place_market("BTCUSDT", "SELL", q * 2, "manual-flip")            # ahora está SHORT: contradice la señal LONG
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["orphans"], ["BTCUSDT"])
        self.assertEqual(cond_orders(e), [])
        self.assertIn("orphan:BTCUSDT", e.store.active_alerts())

    def test_excess_quantity_is_flagged_and_only_owned_quantity_protected(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        owned = e.ex.get_positions()[0].qty
        e.ex.place_market("BTCUSDT", "BUY", D("0.5"), "manual-add")
        for c in cond_orders(e):
            e.ex.cancel_order("BTCUSDT", c, True)
        e.restart(path)
        e.rec.reconcile()
        self.assertIn("excess:BTCUSDT", e.store.active_alerts())
        self.assertTrue(all(o.qty == owned for o in e.ex.get_open_orders()))

    def test_unreadable_exchange_state_blocks_entries_until_verified(self):
        e, path = new_env()
        e.restart(path)
        e.ex.positions_error = TransportError("sin red")
        rep = e.rec.reconcile()
        self.assertTrue(rep["incomplete"])
        self.assertIn("reconcile", e.store.active_alerts())
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "STATE_NOT_VERIFIED")
        self.assertEqual(e.ex.calls.count("market"), 0)
        e.ex.positions_error = None
        self.assertFalse(e.rec.reconcile()["incomplete"])
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).status, "OPEN")
        self.assertNotIn("reconcile", e.store.active_alerts())

    def test_triggered_algo_with_position_still_open_does_not_duplicate_protection(self):
        e, path = new_env()
        e.om.submit(sig(), 50_000.0)
        o = e.ex.orders[client_id(SID, "S")]
        e.ex.orders[o.client_id] = type(o)(**{**o.__dict__, "status": "TRIGGERED"}) if hasattr(o, "__dict__") else o
        if e.ex.orders[o.client_id].status != "TRIGGERED":
            from market_radar.paper.sim_exchange import _replace
            e.ex.orders[o.client_id] = _replace(o, "TRIGGERED")
        e.restart(path)
        before = e.ex.calls.count("conditional")
        rep = e.rec.reconcile()
        self.assertEqual(rep["triggered_pending"], [SID])
        self.assertEqual(e.ex.calls.count("conditional"), before)
        self.assertIn(f"triggered:{SID}", e.store.active_alerts())


class ProtectionIsVerified(unittest.TestCase):
    def test_stop_acknowledged_but_absent_triggers_confirmed_emergency_close(self):
        e, _ = new_env()
        e.ex.drop_conditional_ack = True                                      # la respuesta de envío dice OK; el exchange no la tiene
        r = e.om.submit(sig(), 50_000.0)
        self.assertEqual((r.status, r.reason), ("FAILED", "STOP_NOT_PLACED"))
        self.assertEqual(e.ex.get_positions(), [])
        self.assertIn("EMERGENCY_CLOSE", e.store.reconstruct(SID))
        self.assertNotIn("POSITION_OPEN", e.store.reconstruct(SID))

    def test_emergency_close_not_confirmed_halts_entries_with_persistent_alert(self):
        e, path = new_env()
        e.ex.fail_conditional = True
        e.ex.ignore_reduce_only = True                                        # el cierre se acepta pero no se ejecuta
        r = e.om.submit(sig(), 50_000.0)
        self.assertEqual(r.status, "FAILED")
        self.assertEqual(len(e.ex.get_positions()), 1)
        self.assertIn("EMERGENCY_CLOSE_FAILED", e.store.reconstruct(SID))
        self.assertNotIn("EMERGENCY_CLOSE", e.store.reconstruct(SID))
        self.assertTrue(e.risk.s.manual_halt)
        self.assertIn("halt:BTCUSDT", e.store.active_alerts())
        e.restart(path)
        e.rec.reconcile()
        self.assertTrue(e.risk.s.manual_halt)                                 # el halt sobrevive al reinicio
        before = e.ex.calls.count("market")
        self.assertNotEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).status, "OPEN")
        self.assertEqual(e.ex.calls.count("market"), before)
        self.assertEqual(e.risk.check_entry(__import__("market_radar.tests.test_risk_math", fromlist=["x"]).PortfolioLimits().plan("ETHUSDT"),
                                            10_000.0, 10_000.0, NOW, []).reason, "MANUAL_HALT")

    def test_emergency_close_with_unreadable_positions_is_not_assumed_closed(self):
        e, _ = new_env()
        e.ex.fail_conditional = True
        e.ex.positions_error = None
        real = e.ex.get_positions
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] > 2:                                                # lecturas previas (entrada y fill) funcionan
                raise TransportError("sin red")
            return real()
        e.ex.get_positions = flaky
        e.om.submit(sig(), 50_000.0)
        self.assertTrue(e.risk.s.manual_halt)
        self.assertIn("halt:BTCUSDT", e.store.active_alerts())


class AlgoValidationGate(unittest.TestCase):
    def test_operational_testnet_stays_blocked_while_algo_reconciliation_is_unvalidated(self):
        self.assertFalse(adapter_mod.ALGO_RECONCILIATION_VALIDATED)
        env = {k: v for k, v in os.environ.items() if not k.startswith("BINANCE_")}
        env.update({"BINANCE_TESTNET_API_KEY": "k", "BINANCE_TESTNET_API_SECRET": "s"})
        r = subprocess.run([sys.executable, "-m", "market_radar.runtime.run_bot", "--testnet"], capture_output=True, text=True,
                           env=env, cwd=str(ROOT), timeout=60)
        self.assertEqual(r.returncode, 6)
        self.assertIn("Algo", r.stderr)


if __name__ == "__main__":
    unittest.main()
