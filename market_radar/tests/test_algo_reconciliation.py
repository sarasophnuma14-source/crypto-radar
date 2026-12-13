"""R8 — modelo de identificadores y reconciliación de órdenes condicionales (Algo) de Binance USDⓈ-M Futures.

PROCEDENCIA: la estructura y los parámetros documentados de los endpoints Algo (`/fapi/v1/algoOrder`, `/fapi/v1/openAlgoOrders`)
se contrastaron con la documentación oficial USDⓈ-M Futures. Los objetos JSON de esta suite son fixtures sintéticos basados en esos
esquemas (no capturas oficiales ni respuestas reales de Testnet); las órdenes normales y los fills también son datos sintéticos.
Estas pruebas verifican el contrato que construye el adaptador y la lógica ante esos datos, pero NO demuestran conectividad ni
compatibilidad operacional con Testnet. La bandera debe seguir en False hasta validación externa autorizada:
`ALGO_RECONCILIATION_VALIDATED` debe seguir en False hasta una validación externa autorizada en Testnet.
"""
import copy
import os
import tempfile
import unittest
from decimal import Decimal as D
from urllib.parse import parse_qsl, urlsplit

from market_radar.connectors.binance.errors import TransportError
from market_radar.execution import adapter as adapter_mod
from market_radar.execution.adapter import BinanceTestnetAdapter, _order
from market_radar.execution.order_manager import client_id
from market_radar.persistence import SignalStatus
from market_radar.tests.test_execution import CREDS, FakeSigned, resp, sig
from market_radar.tests.test_execution_audit import NOW, SID, Env

SYM = "BTCUSDT"
STOP = client_id(SID, "S")

# forma esperada (NO oficial verificada) — el orderId/actualOrderId numérico de la orden normal difiere del algoId
ALGO_NEW = {"algoId": 2146760, "clientAlgoId": STOP, "algoType": "CONDITIONAL", "orderType": "STOP_MARKET", "symbol": SYM,
            "side": "SELL", "positionSide": "BOTH", "quantity": "0.020", "algoStatus": "NEW", "triggerPrice": "49500.0",
            "workingType": "MARK_PRICE", "reduceOnly": True, "createTime": NOW, "updateTime": NOW, "triggerTime": 0}
ALGO_TRIGGERED = dict(ALGO_NEW, algoStatus="TRIGGERED", actualOrderId="8886774", actualPrice="49490.0", triggerTime=NOW + 5)
REGULAR = {"orderId": 8886774, "symbol": SYM, "status": "FILLED", "clientOrderId": "unrelated-auto-id", "avgPrice": "49490.0",
           "origQty": "0.020", "executedQty": "0.020", "type": "MARKET", "side": "SELL", "reduceOnly": True}
TRADES = [{"symbol": SYM, "id": 1, "orderId": 8886774, "side": "SELL", "price": "49490.0", "qty": "0.020", "realizedPnl": "-10.2",
           "commission": "0.5", "time": NOW + 6, "clientOrderId": "unrelated-auto-id"}]


def adapter(responses):
    t = FakeSigned(responses)
    return BinanceTestnetAdapter(CREDS, transport=t, clock_ms=lambda: NOW, sleep=lambda s: None), t


def query(url):
    return dict(parse_qsl(urlsplit(url).query))


class IdentifierModelTests(unittest.TestCase):
    def test_create_response_keeps_algo_id_and_client_algo_id_apart(self):
        a, t = adapter([resp(body=ALGO_NEW)])
        o = a.place_conditional(SYM, "SELL", "STOP_MARKET", D("49500"), D("0.02"), STOP)
        self.assertEqual((o.client_id, o.order_id, o.actual_order_id, o.status, o.is_algo), (STOP, "2146760", "", "NEW", True))
        m, url, _ = t.calls[0]
        q = query(url)
        self.assertEqual((m, urlsplit(url).path), ("POST", "/fapi/v1/algoOrder"))
        self.assertEqual((q["clientAlgoId"], q["algoType"], q["triggerPrice"], q["reduceOnly"]), (STOP, "CONDITIONAL", "49500", "true"))
        self.assertNotIn("newClientOrderId", q)

    def test_query_triggered_exposes_actual_order_id_distinct_from_algo_id(self):
        a, t = adapter([resp(body=ALGO_TRIGGERED)])
        o = a.get_order(SYM, STOP, algo=True)
        self.assertEqual((o.order_id, o.actual_order_id, o.status), ("2146760", "8886774", "TRIGGERED"))
        self.assertNotEqual(o.order_id, o.actual_order_id)
        self.assertEqual(urlsplit(t.calls[0][1]).path, "/fapi/v1/algoOrder")
        self.assertEqual(query(t.calls[0][1])["clientAlgoId"], STOP)
        self.assertNotIn("symbol", query(t.calls[0][1]))  # Query Algo Order: algoId o clientAlgoId, sin symbol

    def test_open_algo_orders_are_listed_from_their_own_endpoint(self):
        a, t = adapter([resp(body=[]), resp(body=[ALGO_NEW])])
        orders = a.get_open_orders(SYM)
        self.assertEqual([urlsplit(c[1]).path for c in t.calls], ["/fapi/v1/openOrders", "/fapi/v1/openAlgoOrders"])
        self.assertEqual([(o.client_id, o.is_algo, o.actual_order_id) for o in orders], [(STOP, True, "")])

    def test_triggered_regular_order_is_fetched_by_order_id_not_client_id(self):
        a, t = adapter([resp(body=REGULAR)])
        o = a.get_order_by_id(SYM, "8886774")
        q = query(t.calls[0][1])
        self.assertEqual((urlsplit(t.calls[0][1]).path, q["orderId"]), ("/fapi/v1/order", "8886774"))
        self.assertNotIn("origClientOrderId", q)
        self.assertEqual((o.order_id, o.status, o.client_id, o.is_algo), ("8886774", "FILLED", "unrelated-auto-id", False))
        self.assertNotEqual(o.client_id, STOP)            # el clientOrderId resultante NO se asume igual al clientAlgoId

    def test_fills_are_filtered_by_order_id_and_carry_it(self):
        a, t = adapter([resp(body=TRADES)])
        fills = a.get_user_trades(SYM, NOW, "8886774")
        self.assertEqual(query(t.calls[0][1])["orderId"], "8886774")
        self.assertEqual([(f.order_id, f.qty, f.fee) for f in fills], [("8886774", D("0.020"), D("0.5"))])

    def test_cancel_algo_uses_delete_with_client_algo_id(self):
        a, t = adapter([resp(body=dict(ALGO_NEW, algoStatus="CANCELED"))])
        self.assertTrue(a.cancel_order(SYM, STOP, algo=True))
        m, url, _ = t.calls[0]
        self.assertEqual((m, urlsplit(url).path, query(url)["clientAlgoId"]), ("DELETE", "/fapi/v1/algoOrder", STOP))
        self.assertNotIn("symbol", query(url))  # Cancel Algo Order no documenta symbol

    def test_missing_status_is_unknown_never_new(self):
        j = {k: v for k, v in ALGO_NEW.items() if k != "algoStatus"}
        self.assertEqual(_order(j, True).status, "UNKNOWN")
        self.assertEqual(_order(dict(j, algoStatus=None), True).status, "UNKNOWN")

    def test_flag_remains_false(self):
        self.assertIs(adapter_mod.ALGO_RECONCILIATION_VALIDATED, False)


def open_env_with_stop_state(algo_json=None, regular=REGULAR, regular_error=None):
    """Posición real abierta (simulador) cuya pata STOP se hace aparecer, ante el reconciliador, con la respuesta indicada.
    El simulador solo aporta la posición y la pata TP; el estado de la pata STOP viene de las respuestas JSON de arriba."""
    path = os.path.join(tempfile.mkdtemp(), "s.sqlite3")
    e = Env(path)
    assert e.om.submit(sig(), 50_000.0).status == "OPEN"
    e.ex.cancel_order(SYM, STOP, True)                       # la pata STOP ya no está entre las abiertas
    script(e, algo_json, regular, regular_error)
    e.restart(path)
    script(e, algo_json, regular, regular_error)
    return e, path


def script(e, algo_json, regular=REGULAR, regular_error=None):
    real_get, real_by_id = type(e.ex).get_order, type(e.ex).get_order_by_id

    def get_order(symbol, cid, algo=False):
        if algo and cid == STOP and algo_json is not None:
            return _order(copy.deepcopy(algo_json), True)
        return real_get(e.ex, symbol, cid, algo)

    def by_id(symbol, oid):
        if regular_error is not None:
            raise regular_error
        if regular is not None and str(regular["orderId"]) == oid:
            return _order(copy.deepcopy(regular))
        return real_by_id(e.ex, symbol, oid)
    e.ex.get_order, e.ex.get_order_by_id = get_order, by_id


def conditionals(e):
    return e.ex.calls.count("conditional")


class TriggeredOrderReconciliationTests(unittest.TestCase):
    def test_new_stop_is_live_nothing_is_duplicated(self):
        e, _ = open_env_with_stop_state(ALGO_NEW)
        before = conditionals(e)
        rep = e.rec.reconcile()
        self.assertEqual((conditionals(e), rep["triggered_pending"], rep["incomplete"]), (before, [], []))

    def test_triggered_and_filled_with_position_open_is_not_duplicated_nor_declared_protected(self):
        e, _ = open_env_with_stop_state(ALGO_TRIGGERED)
        before = conditionals(e)
        rep = e.rec.reconcile()
        self.assertEqual(conditionals(e), before)
        self.assertEqual((rep["triggered_pending"], rep["protected"]), ([SID], []))
        self.assertIn(f"triggered:{SID}", e.store.active_alerts())
        ev = [x for x in e.store.events(SID) if x["type"] == "RECONCILE_TRIGGERED_POSITION_OPEN"][0]["payload"]
        self.assertEqual((ev["state"], ev["algo_id"], ev["actual_order_id"]), ("FIRED_EXECUTED", "2146760", "8886774"))

    def test_triggering_without_actual_order_id_is_pending_not_duplicated(self):
        e, _ = open_env_with_stop_state(dict(ALGO_NEW, algoStatus="TRIGGERING"))
        before = conditionals(e)
        rep = e.rec.reconcile()
        self.assertEqual((conditionals(e), rep["triggered_pending"], rep["protected"]), (before, [SID], []))
        self.assertEqual(e.om.algo_resolution(SYM, STOP)[0], "FIRED_PENDING")

    def test_partially_executed_trigger_order_is_pending_not_duplicated(self):
        part = dict(REGULAR, status="PARTIALLY_FILLED", executedQty="0.008")
        e, _ = open_env_with_stop_state(ALGO_TRIGGERED, regular=part)
        before = conditionals(e)
        rep = e.rec.reconcile()
        self.assertEqual((conditionals(e), rep["triggered_pending"], rep["incomplete"]), (before, [SID], []))
        self.assertEqual(e.om.algo_resolution(SYM, STOP)[0], "FIRED_PENDING")

    def test_unprovable_states_block_entries_and_keep_a_persistent_alert(self):
        cases = {
            "triggered without actualOrderId": (dict(ALGO_TRIGGERED, actualOrderId=""), REGULAR, None),
            "finished without actualOrderId": (dict(ALGO_TRIGGERED, algoStatus="FINISHED", actualOrderId=None), REGULAR, None),
            "undocumented status": (dict(ALGO_NEW, algoStatus="SOMETHING_NEW"), REGULAR, None),
            "status missing": ({k: v for k, v in ALGO_NEW.items() if k != "algoStatus"}, REGULAR, None),
            "actual order not found": (ALGO_TRIGGERED, dict(REGULAR, orderId=1), None),
            "actual order query failed": (ALGO_TRIGGERED, REGULAR, TransportError("sin red")),
            "actual order of another symbol": (ALGO_TRIGGERED, dict(REGULAR, symbol="ETHUSDT"), None),
            "actual order in unknown status": (ALGO_TRIGGERED, dict(REGULAR, status="WEIRD"), None),
        }
        for name, (algo, regular, error) in cases.items():
            with self.subTest(name):
                e, _ = open_env_with_stop_state(algo, regular, error)
                before = (conditionals(e), e.ex.calls.count("market"))
                rep = e.rec.reconcile()
                self.assertTrue(rep["incomplete"], name)
                self.assertEqual(rep["protected"], [])
                self.assertEqual((conditionals(e), e.ex.calls.count("market")), before)       # ni duplica ni cierra a ciegas
                self.assertIn("reconcile", e.store.active_alerts())
                self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:9"), 50_000.0).reason, "STATE_NOT_VERIFIED")

    def test_block_survives_restart_until_state_is_proven(self):
        e, path = open_env_with_stop_state(dict(ALGO_TRIGGERED, actualOrderId=""))
        e.rec.reconcile()
        e.restart(path)
        script(e, dict(ALGO_TRIGGERED, actualOrderId=""))
        self.assertTrue(e.rec.reconcile()["incomplete"])
        self.assertEqual(e.om.submit(sig(sid="BTCUSDT:LONG:9"), 50_000.0).reason, "STATE_NOT_VERIFIED")
        script(e, ALGO_TRIGGERED)                                   # ahora el exchange demuestra el estado
        self.assertFalse(e.rec.reconcile()["incomplete"])
        self.assertNotIn("reconcile", e.store.active_alerts())

    def test_stop_triggered_but_its_order_was_rejected_closes_the_unprotected_position(self):
        e, _ = open_env_with_stop_state(ALGO_TRIGGERED, dict(REGULAR, status="EXPIRED", executedQty="0"))
        rep = e.rec.reconcile()
        self.assertEqual(rep["failed"], [SID])
        self.assertEqual(e.status(), SignalStatus.FAILED)
        self.assertEqual(e.ex.get_positions(), [])                  # el cierre se confirmó consultando la posición

    def test_cancelled_or_expired_stop_is_replaced_and_verified(self):
        for status in ("CANCELED", "EXPIRED"):
            with self.subTest(status):
                e, _ = open_env_with_stop_state(dict(ALGO_NEW, algoStatus=status))
                script(e, None)                                     # tras reponerla se consulta el estado real (simulador)
                rep = e.rec.reconcile()
                self.assertEqual(rep["protected"], [SID])
                self.assertEqual(e.om.algo_resolution(SYM, STOP)[0], "LIVE")

    def test_lost_response_when_replacing_the_stop_does_not_duplicate_it(self):
        e, path = open_env_with_stop_state(None)
        e.ex.ghost_next_write = True                                # se ejecuta pero la respuesta se pierde
        rep = e.rec.reconcile()
        self.assertEqual(rep["protected"], [SID])
        self.assertEqual(sum(1 for o in e.ex.get_open_orders() if o.client_id == STOP), 1)

    def test_algo_query_failure_does_not_declare_protection_proven(self):
        e, _ = open_env_with_stop_state(None)
        e.ex.order_query_error = TransportError("sin red")
        self.assertEqual(e.om.algo_resolution(SYM, STOP)[0], "ERROR")


class RestartAfterTriggerTests(unittest.TestCase):
    def test_restart_after_trigger_finalizes_by_actual_order_id(self):
        path = os.path.join(tempfile.mkdtemp(), "s.sqlite3")
        e = Env(path)
        self.assertEqual(e.om.submit(sig(), 50_000.0).status, "OPEN")
        e.ex.set_price(SYM, 49_400.0)                               # dispara el stop: nace una orden normal con otro id
        stop = e.ex.get_order(SYM, STOP, True)
        self.assertEqual(stop.status, "TRIGGERED")
        self.assertTrue(stop.actual_order_id and stop.actual_order_id != stop.order_id)
        e.restart(path)                                             # el proceso muere tras el disparo
        calls = len(e.ex.calls)
        rep = e.rec.reconcile()
        self.assertEqual(rep["closed"], [SID])
        self.assertEqual(set(e.ex.calls[calls:]), {"cancel"})       # solo se cancela la pata sobrante: ninguna orden nueva
        rec = e.store.get_signal(SID)
        ev = rec["result"]["exit_evidence"]
        self.assertEqual((rec["status"], rec["result"]["exit_reason"]), (SignalStatus.CLOSED, "STOP_LOSS"))
        self.assertEqual((ev["exit_attribution"], ev["actual_order_id"]), ("ORDER_ID_VERIFIED", stop.actual_order_id))
        self.assertGreaterEqual(ev["exit_fills_by_order_id"], 1)

    def test_exit_attribution_is_unverified_when_actual_order_cannot_be_proven(self):
        path = os.path.join(tempfile.mkdtemp(), "s.sqlite3")
        e = Env(path)
        e.om.submit(sig(), 50_000.0)
        e.ex.set_price(SYM, 49_400.0)
        e.restart(path)
        e.ex.get_order_by_id = lambda *a, **k: None
        e.rec.reconcile()
        ev = e.store.get_signal(SID)["result"]["exit_evidence"]
        self.assertEqual(ev["exit_attribution"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
