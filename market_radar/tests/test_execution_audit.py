"""Pruebas de la auditoría correctiva: resultado ambiguo de entradas, riesgo posterior al fill y estado de riesgo."""
import ast
import os
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from market_radar.connectors.binance.errors import BinanceAPIError, TransportError
from market_radar.execution.adapter import OrderOutcomeUnknown
from market_radar.execution.order_manager import OrderManager, client_id
from market_radar.execution.reconciler import Reconciler
from market_radar.paper.sim_exchange import SimExchange
from market_radar.persistence import AuditStore, SignalStatus
from market_radar.risk import RiskManager, RiskParams
from market_radar.tests.test_execution import INST, NOW, sig

SID = "BTCUSDT:LONG:1"


class Env:
    def __init__(self, path=":memory:", params=None):
        self.now = NOW
        self.ex = SimExchange(10_000.0, start_ms=NOW)
        self.ex.set_price("BTCUSDT", 50_000.0)
        self.store = AuditStore(path, clock_ms=lambda: self.now)
        self.params = params or RiskParams()
        self.build()

    def build(self, store=None):
        if store is not None:
            self.store = store
        self.risk = RiskManager(self.params)
        self.om = OrderManager(self.ex, self.store, self.risk, lambda s: INST if s == "BTCUSDT" else None,
                               clock_ms=lambda: self.now, sleep=lambda s: None)
        self.rec = Reconciler(self.ex, self.store, self.om)

    def restart(self, path):
        self.store.close()
        self.build(AuditStore(path, clock_ms=lambda: self.now))

    def status(self, sid=SID):
        return self.store.get_signal(sid)["status"]

    def market_fills(self, sid=SID):
        return [f for f in self.ex.fills if f.client_id == client_id(sid, "E")]


class AmbiguousEntryTests(unittest.TestCase):
    def test_timeout_with_accepted_execution_is_found_after_several_queries(self):
        e = Env()
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 2                      # el exchange tarda 3 consultas en mostrar la orden
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "OPEN")
        self.assertEqual(len(e.market_fills()), 1)
        self.assertEqual(e.status(), SignalStatus.OPEN)

    def test_timeout_accepted_but_hidden_stays_pending_then_recovers_without_resend(self):
        e = Env()
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 4                      # las 3 consultas de _enter fallan: PENDING, no FAILED
        r = e.om.submit(sig(), 50_000.0)
        self.assertEqual((r.status, r.reason), ("PENDING", "ENTRY_OUTCOME_UNKNOWN"))
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertEqual(len(e.ex.get_positions()), 1)                       # la posición existe en el exchange
        self.assertEqual(e.ex.get_open_orders(), [])                         # y aún sin protección
        self.assertIn(SID, e.store.active_alerts())
        self.assertEqual(e.om.resolve_unresolved(), {SID: "OPEN"})           # se resuelve por fills + posición
        self.assertEqual(len(e.market_fills()), 1)                           # jamás reenviada
        self.assertEqual({o.type for o in e.ex.get_open_orders()}, {"STOP_MARKET", "TAKE_PROFIT_MARKET"})
        self.assertEqual(e.store.active_alerts(), {})
        self.assertIn("ENTRY_RECOVERED", e.store.reconstruct(SID))

    def ambiguous_no_evidence(self, e):
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 5
        e.om.submit(sig(), 50_000.0)
        e.ex.get_user_trades = lambda s, t: []                               # ni orden ni fills con el clientOrderId

    def assert_not_adopted(self, e):
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertEqual(e.ex.get_open_orders(), [])                         # ningún SL/TP sobre posición ajena
        self.assertEqual(e.ex.calls.count("market"), 1)                      # ninguna segunda entrada
        self.assertIn(SID, e.store.active_alerts())
        self.assertIn("BTCUSDT", e.risk.s.open_symbols)
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:9"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        self.assertNotIn("ENTRY_ADOPTED_FROM_POSITION", e.store.reconstruct(SID))
        self.assertNotIn("ENTRY_RECOVERED", e.store.reconstruct(SID))

    def test_manual_long_position_is_not_adopted_by_ambiguous_long_entry(self):
        e = Env()
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]                    # el bot no llegó a ejecutar nada
        e.om.submit(sig(), 50_000.0)
        e.ex.place_market("BTCUSDT", "BUY", D("0.01"), "manual-btc")        # posición manual LONG, menor que la planificada
        e.ex.get_user_trades = lambda s, t: []
        before = e.ex.calls.count("market")
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})
        self.assertEqual(e.ex.calls.count("market"), before)                 # ninguna segunda entrada
        self.assertEqual(e.ex.get_open_orders(), [])
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertIn("ORPHAN_POSITION_DETECTED", e.store.reconstruct(SID))
        self.assertIn("orphan:BTCUSDT", e.store.active_alerts())
        e.now += 10 * e.params.unresolved_grace_ms                           # ni el periodo de gracia la libera
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})

    def test_position_of_other_system_with_smaller_qty_without_evidence_is_not_adopted(self):
        e = Env()
        self.ambiguous_no_evidence(e)        # la posición del propio bot existe pero SIN evidencia de propiedad -> tampoco se adopta
        self.assert_not_adopted(e)
        self.assertIn("ORPHAN_POSITION_DETECTED", e.store.reconstruct(SID))

    def test_opposite_direction_position_is_not_adopted(self):
        e = Env()
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        e.om.submit(sig(), 50_000.0)
        e.ex.place_market("BTCUSDT", "SELL", D("0.01"), "manual-short")
        e.ex.get_user_trades = lambda s, t: []
        e.now += 10 * e.params.unresolved_grace_ms
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})
        self.assertEqual(e.ex.get_open_orders(), [])
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)

    def test_order_and_fills_with_correct_client_id_recover_and_protect(self):
        e = Env()
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 4
        e.om.submit(sig(), 50_000.0)
        self.assertEqual(e.om.resolve_unresolved(), {SID: "OPEN"})
        self.assertEqual(len(e.market_fills()), 1)
        self.assertEqual({o.type for o in e.ex.get_open_orders()}, {"STOP_MARKET", "TAKE_PROFIT_MARKET"})

    def test_restart_during_unproven_position_keeps_block_and_manual_resolution_is_audited(self):
        path = os.path.join(tempfile.mkdtemp(), "s.sqlite3")
        e = Env(path)
        self.ambiguous_no_evidence(e)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["unresolved"], [SID])
        self.assertIn("BTCUSDT", rep["orphans"])                             # posición sin propiedad demostrada: huérfana
        self.assertIn("BTCUSDT", e.risk.s.open_symbols)
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertEqual(e.ex.get_open_orders(), [])
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:9"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        e.om.mark_resolved_manually(SID, "revisado por operador")
        self.assertIn("MANUAL_RESOLUTION", str(e.store.events(SID)))

    def test_timeout_without_execution_blocks_symbol_until_grace_then_releases(self):
        e = Env()
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "PENDING")
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "DUPLICATE")
        r = e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0)                 # otra señal, mismo símbolo
        self.assertEqual(r.reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})     # aún dentro del periodo de gracia
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertIn(SID, e.store.active_alerts())
        self.assertIn("BTCUSDT", e.risk.s.open_symbols)                      # exposición reservada
        e.now += e.params.unresolved_grace_ms
        self.assertEqual(e.om.resolve_unresolved(), {SID: "ENTRY_NEVER_REACHED_EXCHANGE"})
        self.assertEqual(e.status(), SignalStatus.FAILED)
        self.assertEqual(e.store.active_alerts(), {})
        self.assertNotIn("BTCUSDT", e.risk.s.open_symbols)
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:3"), 50_000.0).status, "OPEN")
        self.assertEqual(e.ex.calls.count("market"), 2)                      # 1 intento ambiguo + 1 señal nueva; ningún reenvío

    def test_exchange_inconsistency_never_resolves_to_failed(self):
        e = Env()
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        e.om.submit(sig(), 50_000.0)
        e.now += 10 * e.params.unresolved_grace_ms
        e.ex.order_query_error = TransportError("sin red")
        self.assertEqual(e.om.resolve_unresolved(), {SID: "UNRESOLVED"})     # no se puede consultar: sigue bloqueado
        self.assertEqual(e.status(), SignalStatus.ENTRY_UNRESOLVED)
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        e.ex.order_query_error = None
        self.assertEqual(e.om.resolve_unresolved(), {SID: "ENTRY_NEVER_REACHED_EXCHANGE"})

    def test_order_found_live_is_cancelled_not_left_working(self):
        e = Env()
        e.ex.partial_fraction = D("0.5")                                     # queda PARTIALLY_FILLED y viva
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 4
        r = e.om.submit(sig(), 50_000.0)
        self.assertEqual(e.ex.orders[client_id(SID, "E")].status, "PARTIALLY_FILLED")
        self.assertEqual(r.status, "PENDING")
        self.assertEqual(e.om.resolve_unresolved(), {SID: "OPEN"})
        self.assertEqual(e.ex.orders[client_id(SID, "E")].status, "CANCELED")
        self.assertEqual(len(e.market_fills()), 1)

    def test_restart_during_ambiguous_state_keeps_block_and_recovers(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sqlite3")
        e = Env(path)
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 4
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "PENDING")
        e.restart(path)                                                      # el proceso muere y arranca de nuevo
        self.assertIn(SID, e.store.active_alerts())                          # la alerta sobrevive
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "DUPLICATE")
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        rep = e.rec.reconcile()
        self.assertEqual(rep["orphans"], [])
        self.assertEqual(e.status(), SignalStatus.OPEN)
        self.assertEqual(len(e.market_fills()), 1)
        self.assertEqual(len(e.ex.get_open_orders()), 2)
        e.store.close()

    def test_restart_without_resolution_stays_unresolved_and_reports(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sqlite3")
        e = Env(path)
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        e.om.submit(sig(), 50_000.0)
        e.restart(path)
        rep = e.rec.reconcile()
        self.assertEqual(rep["unresolved"], [SID])
        self.assertIn("BTCUSDT", e.risk.s.open_symbols)
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).reason, "SYMBOL_BLOCKED_UNRESOLVED_ENTRY")
        e.store.close()

    def test_manual_resolution_is_audited(self):
        e = Env()
        e.ex.fail_next = [OrderOutcomeUnknown("timeout")]
        e.om.submit(sig(), 50_000.0)
        e.om.mark_resolved_manually(SID, "verificado en Binance: sin orden")
        self.assertEqual(e.status(), SignalStatus.FAILED)
        self.assertIn("ENTRY_UNRESOLVED_SETTLED", e.store.reconstruct(SID))
        with self.assertRaises(ValueError):
            e.om.mark_resolved_manually(SID, "otra vez")

    def test_definitive_exchange_rejection_remains_failed(self):
        e = Env()
        e.ex.fail_next = [BinanceAPIError(400, -2019, "Margin is insufficient")]
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "ENTRY_REJECTED")
        self.assertEqual(e.status(), SignalStatus.FAILED)


def planned_qty(e, sid=SID):
    return D(next(x for x in e.store.events(sid) if x["type"] == "ENTRY_SENT")["payload"]["qty"])


class PostFillRiskTests(unittest.TestCase):
    def open_(self, e, **kw):
        r = e.om.submit(sig(**kw), 50_000.0)
        return r, e.store.get_signal(SID)

    def stop_order(self, e):
        return next(o for o in e.ex.get_open_orders() if o.type == "STOP_MARKET")

    def test_slippage_above_assumption_reduces_position_and_never_widens_stop(self):
        e = Env()
        e.ex.adverse_slippage = D("50")                   # 10 bps, frente a 2 bps supuestos
        r, rec = self.open_(e)
        self.assertEqual(r.status, "OPEN")
        pl = rec["plan"]
        self.assertGreater(pl["risk_recalculated"], pl["risk_budget"])        # el riesgo real excedía el presupuesto
        self.assertLessEqual(pl["risk_recalculated_after"], pl["risk_budget"] * (1 + 1e-9))
        pos = e.ex.get_positions()[0]
        self.assertLess(pos.qty, planned_qty(e))
        self.assertEqual(pos.qty, D(pl["risk_reduced_qty"]))
        self.assertEqual(self.stop_order(e).trigger_price, D("49500.0"))     # stop intacto
        self.assertEqual(self.stop_order(e).qty, pos.qty)
        types = e.store.reconstruct(SID)
        self.assertIn("RISK_RECALCULATED", types)
        self.assertIn("RISK_REDUCED", types)
        ev = next(x for x in e.store.events(SID) if x["type"] == "RISK_RECALCULATED")
        self.assertGreater(ev["payload"]["recalculated"], ev["payload"]["predicted"])

    def test_real_loss_at_stop_never_exceeds_budget_after_slippage(self):
        e = Env()
        e.ex.adverse_slippage = D("50")
        self.open_(e)
        st = self.stop_order(e)
        e.ex.set_price("BTCUSDT", float(st.trigger_price))
        closed = e.om.sync_closed()
        self.assertEqual(closed[0]["exit_reason"], "STOP_LOSS")
        self.assertLessEqual(-closed[0]["net_pnl"], 100.0 * 1.0001 + 0.5)    # 1 % de 10 000 (+ slippage de salida del sim = 0)

    def test_fill_within_budget_keeps_full_size(self):
        e = Env()
        e.ex.adverse_slippage = D("5")                    # 1 bp < 2 bps supuestos
        r, rec = self.open_(e)
        pl = rec["plan"]
        self.assertEqual(D(pl["filled_qty"]), planned_qty(e))
        self.assertNotIn("RISK_REDUCED", e.store.reconstruct(SID))
        self.assertLessEqual(pl["risk_recalculated"], pl["risk_budget"] * (1 + 1e-9))
        self.assertNotEqual(pl["risk_recalculated"], pl["risk_predicted"])    # difiere porque se usó el fill real

    def test_partial_fill_protects_only_real_position(self):
        e = Env()
        e.ex.partial_fraction = D("0.5")
        r, rec = self.open_(e)
        self.assertEqual(r.status, "OPEN")
        pos = e.ex.get_positions()[0]
        self.assertAlmostEqual(float(pos.qty / planned_qty(e)), 0.5, delta=0.01)
        self.assertEqual(self.stop_order(e).qty, pos.qty)
        self.assertLessEqual(rec["plan"]["risk_recalculated"], rec["plan"]["risk_budget"])
        self.assertEqual(e.ex.orders[client_id(SID, "E")].status, "CANCELED")  # remanente cancelado

    def test_partial_fill_plus_heavy_slippage_reduces(self):
        e = Env()
        e.ex.partial_fraction = D("0.9")
        e.ex.adverse_slippage = D("500")
        r, rec = self.open_(e)
        self.assertIn(r.status, ("OPEN", "FAILED"))
        for p in e.ex.get_positions():
            self.assertLessEqual(float(p.qty) * (float(p.entry_price) - 49500 + 0.0005 * (float(p.entry_price) + 49500)),
                                 100.0 * 1.001)

    def test_failed_reduction_closes_the_position(self):
        e = Env()
        e.ex.adverse_slippage = D("50")
        orig = e.ex.place_market

        def flaky(sym, side, qty, cid, reduce_only=False):
            if cid.endswith("-R"):
                raise BinanceAPIError(400, -1111, "precisión")
            return orig(sym, side, qty, cid, reduce_only)
        e.ex.place_market = flaky
        r, _ = self.open_(e)
        self.assertEqual((r.status, r.reason), ("FAILED", "RISK_EXCEEDED_AFTER_FILL"))
        self.assertEqual(e.ex.get_positions(), [])
        self.assertIn("EMERGENCY_CLOSE", e.store.reconstruct(SID))
        self.assertIn("RISK_REDUCE_FAILED", e.store.reconstruct(SID))

    def test_reduction_not_confirmed_by_exchange_state_closes_position(self):
        e = Env()
        e.ex.adverse_slippage = D("50")
        orig = e.ex.place_market
        e.ex.place_market = lambda sym, side, qty, cid, reduce_only=False: (
            orig(sym, side, qty, cid, reduce_only) if not cid.endswith("-R") else None)   # «éxito» sin efecto
        r, _ = self.open_(e)
        self.assertEqual(r.reason, "RISK_EXCEEDED_AFTER_FILL")
        self.assertEqual(e.ex.get_positions(), [])

    def test_recovered_entry_goes_through_the_same_check(self):
        e = Env()
        e.ex.adverse_slippage = D("50")
        e.ex.ghost_next_write = True
        e.ex.hide_order_queries = 4
        e.om.submit(sig(), 50_000.0)
        e.om.resolve_unresolved()
        self.assertIn("RISK_RECALCULATED", e.store.reconstruct(SID))
        pl = e.store.get_signal(SID)["plan"]
        self.assertLessEqual(pl["risk_recalculated_after"], pl["risk_budget"] * (1 + 1e-9))


class DailyLossAndRestoreTests(unittest.TestCase):
    def eth_loss(self, e, drop):
        e.ex.set_price("ETHUSDT", 3000.0)
        e.ex.place_market("ETHUSDT", "BUY", D("1"), "manual-eth")
        e.ex.set_price("ETHUSDT", 3000.0 - drop)

    def test_unrealized_loss_counts_toward_daily_limit(self):
        e = Env()
        self.eth_loss(e, 400)                              # -400 no realizado > 3 % de ~10 000
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "DAILY_LOSS_LIMIT")

    def test_small_unrealized_loss_does_not_block(self):
        e = Env()
        self.eth_loss(e, 100)
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "OPEN")

    def test_unrealized_profit_does_not_offset_realized_loss(self):
        e = Env()
        e.om.risk.start_day_if_needed(NOW, 10_000.0)
        e.risk.record_close("X", -350.0, NOW)
        self.eth_loss(e, -2000)                            # ganancia no realizada enorme
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "DAILY_LOSS_LIMIT")

    def test_unknown_unrealized_pnl_blocks_entries(self):
        e = Env()
        self.eth_loss(e, 0)
        e.ex.hide_unrealized = True
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "UNREALIZED_PNL_UNAVAILABLE")
        self.assertNotIn("market", e.ex.calls[1:])         # solo la orden manual del ETH

    def test_no_positions_means_unrealized_is_known_zero(self):
        e = Env()
        e.ex.hide_unrealized = True
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "OPEN")

    def test_real_exposure_from_exchange_is_enforced(self):
        e = Env(params=RiskParams(max_total_notional_x=0.5))
        self.eth_loss(e, 0)
        e.ex.place_market("ETHUSDT", "BUY", D("1.5"), "manual-eth2")      # 7 500 nocional > 0.5 x equity
        self.assertEqual(e.risk.s.open_symbols, {})                       # la contabilidad interna no lo conoce
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "EXPOSURE_LIMIT")

    def test_check_entry_is_always_called_with_explicit_unrealized(self):
        src = Path(__file__).resolve().parents[1] / "execution" / "order_manager.py"
        calls = [n for n in ast.walk(ast.parse(src.read_text())) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "check_entry"]
        self.assertTrue(calls)
        for c in calls:
            self.assertGreaterEqual(len(c.args) + len(c.keywords), 6)

    def test_restart_restores_pause_halt_and_daily_loss(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sqlite3")
        e = Env(path)
        e.risk.start_day_if_needed(NOW, 10_000.0)
        for _ in range(3):
            e.risk.record_close("BTCUSDT", -50.0, NOW)
        e.risk.s.manual_halt = True
        e.store.put("risk", e.risk.snapshot())
        e.restart(path)
        e.rec.reconcile()
        s = e.risk.s
        self.assertEqual((s.consecutive_losses, s.manual_halt, round(s.realized_today)), (3, True, -150))
        self.assertGreater(s.paused_until_ms, NOW)
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "MANUAL_HALT")
        e.risk.resume()
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:2"), 50_000.0).status, "OPEN")
        e.store.close()

    def test_restart_restores_daily_loss_limit(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sqlite3")
        e = Env(path)
        e.risk.start_day_if_needed(NOW, 10_000.0)
        e.risk.record_close("ETHUSDT", -400.0, NOW)
        e.store.put("risk", e.risk.snapshot())
        e.restart(path)
        e.rec.reconcile()
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "DAILY_LOSS_LIMIT")
        e.store.close()

    def test_halt_after_failed_emergency_close_survives_restart(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sqlite3")
        e = Env(path)
        e.ex.fail_conditional = True
        orig, n = e.ex.place_market, []

        def flaky(*a, **k):
            n.append(1)
            if len(n) > 1:
                raise BinanceAPIError(500, -1, "down")
            return orig(*a, **k)
        e.ex.place_market = flaky
        e.om.submit(sig(), 50_000.0)
        self.assertTrue(e.risk.s.manual_halt)
        self.assertIn("halt:BTCUSDT", e.store.active_alerts())
        e.restart(path)
        e.rec.reconcile()
        self.assertTrue(e.risk.s.manual_halt)
        e.store.close()

    def test_old_snapshot_without_day_key_does_not_disable_daily_loss(self):
        rm = RiskManager()
        rm.restore({"realized_today": -1.0})
        self.assertEqual(rm.s.day_start_ms, -1)


if __name__ == "__main__":
    unittest.main()


class UnrealizedPerPositionTests(unittest.TestCase):
    """P0-7: solo cuentan las pérdidas individuales; las ganancias abiertas no compensan nada."""

    def rm(self, realized=0.0):
        rm = RiskManager(RiskParams())
        rm.start_day_if_needed(NOW, 10_000.0)
        if realized:
            rm.record_close("X", realized, NOW)
        return rm

    def test_loss_total_math(self):
        from market_radar.risk.manager import unrealized_loss_total as f
        self.assertEqual(f([-500.0, 400.0]), -500.0)
        self.assertEqual(f([-500.0, -400.0]), -900.0)
        self.assertEqual(f([500.0, 400.0]), 0.0)
        self.assertEqual(f([]), 0.0)
        for bad in ([None], [float("nan")], [float("inf")], [-1.0, None], ["x"], [True], None):
            self.assertIsNone(f(bad), bad)

    def plan(self):
        from market_radar.tests.test_risk_math import PortfolioLimits
        return PortfolioLimits().plan("BTCUSDT")

    def test_mixed_positions_gain_does_not_offset_loss(self):
        # límite diario 3 % de 10 000 = 300: BTC -500 / ETH +400 debe bloquear (con el agregado -100 no bloquearía)
        self.assertEqual(self.rm().check_entry(self.plan(), 10_000.0, 10_000.0, NOW, [-500.0, 400.0]).reason, "DAILY_LOSS_LIMIT")
        self.assertIsNone(self.rm().check_entry(self.plan(), 10_000.0, 10_000.0, NOW, [500.0, 400.0]))

    def test_realized_plus_unrealized_and_exact_threshold(self):
        lim = RiskParams().max_daily_loss_pct * 10_000.0
        rm = self.rm(-200.0)
        self.assertIsNone(rm.check_entry(self.plan(), 10_000.0, 10_000.0, NOW, [-(lim - 200.0) + 0.01]))
        self.assertEqual(rm.check_entry(self.plan(), 10_000.0, 10_000.0, NOW, [-(lim - 200.0)]).reason, "DAILY_LOSS_LIMIT")
        self.assertEqual(self.rm(-200.0).check_entry(self.plan(), 10_000.0, 10_000.0, NOW, [-150.0, -150.0]).reason,
                         "DAILY_LOSS_LIMIT")

    def test_invalid_pnl_blocks(self):
        for bad in (None, [None], [float("nan")], [float("inf")], [-float("inf")]):
            self.assertEqual(self.rm().check_entry(self.plan(), 10_000.0, 10_000.0, NOW, bad).reason, "UNREALIZED_PNL_UNAVAILABLE")

    def test_order_manager_uses_per_position_pnl(self):
        e = Env()
        e.risk.start_day_if_needed(NOW, 10_000.0)
        e.ex.set_price("ETHUSDT", 3_000.0)
        e.ex.set_price("SOLUSDT", 100.0)
        e.ex.place_market("ETHUSDT", "BUY", D("1"), "m-eth")
        e.ex.place_market("SOLUSDT", "BUY", D("100"), "m-sol")
        e.ex.set_price("ETHUSDT", 2_650.0)                  # -350
        e.ex.set_price("SOLUSDT", 104.0)                    # +400
        self.assertEqual(e.om.submit(sig(), 50_000.0).reason, "DAILY_LOSS_LIMIT")
