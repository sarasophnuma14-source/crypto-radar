"""Batería de integración contra Binance USDⓈ-M Futures TESTNET (nunca producción: el adaptador lo impone).

  python -m market_radar.integration.testnet_battery [--symbol BTCUSDT] [--out testnet_report.json]

Cada prueba termina en PASSED / FAILED / NOT_EXECUTED. PASSED solo se asigna tras comprobar el estado REAL devuelto por el
exchange; sin credenciales o sin red TODAS quedan NOT_EXECUTED (nunca se simulan resultados). Exit: 0 todo PASSED, 1 algún
FAILED, 4 NOT_EXECUTED.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from ..execution.adapter import BinanceTestnetAdapter, ExchangeAdapter
from ..execution.credentials import CredentialsMissing, load_testnet_credentials
from ..execution.order_manager import client_id
from ..risk.manager import round_up

PASSED, FAILED, NOT_EXECUTED = "PASSED", "FAILED", "NOT_EXECUTED"
CHECKS = ["1_authenticated_connection", "2_balance", "3_instruments", "4_positions", "5_open_test_position",
          "6_place_stop_loss", "7_place_take_profit", "8_verify_active_orders", "9_cancel_orders",
          "10_reconcile_after_restart"]


class _Report:
    def __init__(self, reason_default: str = ""):
        self.rows: Dict[str, Dict[str, str]] = {c: {"status": NOT_EXECUTED, "detail": reason_default} for c in CHECKS}

    def set(self, name: str, status: str, detail: str = "") -> None:
        self.rows[name] = {"status": status, "detail": detail}

    def exit_code(self) -> int:
        st = {r["status"] for r in self.rows.values()}
        if FAILED in st:
            return 1
        return 0 if st == {PASSED} else 4


def run_battery(adapter_factory: Callable[[], ExchangeAdapter], instruments: Callable[[], list], symbol: str = "BTCUSDT",
                mark_price: Callable[[str], Decimal] = None, sleep: Callable[[float], None] = time.sleep) -> _Report:
    rep = _Report("no ejecutada: dependencia previa no superada")
    run = uuid.uuid4().hex[:10]
    created_orders: List = []                      # (client_id, algo)
    ex: Optional[ExchangeAdapter] = None
    pos_opened = False
    inst = None
    qty = Decimal(0)

    def step(name: str, fn) -> bool:
        try:
            ok, detail = fn()
        except Exception as e:                      # el texto ya viene depurado de secretos por el adaptador
            rep.set(name, FAILED, f"{type(e).__name__}: {e}")
            return False
        rep.set(name, PASSED if ok else FAILED, detail)
        return ok

    try:
        ex = adapter_factory()

        def c1():
            b = ex.get_balance()
            return True, "petición firmada aceptada por el exchange"
        if not step(CHECKS[0], c1):
            return rep

        def c2():
            b = ex.get_balance()
            return b.wallet >= 0 and b.available >= 0, f"wallet={b.wallet} available={b.available}"
        step(CHECKS[1], c2)

        def c3():
            nonlocal inst
            insts = instruments()
            inst = next((i for i in insts if i.symbol == symbol), None)
            if inst is None or not inst.rules_complete:
                return False, f"{symbol} ausente o con reglas incompletas"
            return True, f"{len(insts)} instrumentos; {symbol} tick={inst.tick_size} step={inst.step_size} minNotional={inst.min_notional}"
        if not step(CHECKS[2], c3):
            return rep

        def c4():
            pos = ex.get_positions()
            if any(p.symbol == symbol and p.qty != 0 for p in pos):
                return False, f"ya existe posición en {symbol}; no se abre una de prueba encima"
            return True, f"{len(pos)} posiciones abiertas, ninguna en {symbol}"
        if not step(CHECKS[3], c4):
            return rep

        px = mark_price(symbol)
        qty = round_up(max(inst.min_qty, (inst.min_notional * Decimal("1.5")) / px), inst.step_size)
        sid = f"battery-{run}"
        e_cid = client_id(sid, "E")

        def c5():
            nonlocal pos_opened
            o = ex.place_market(symbol, "BUY", qty, e_cid)
            created_orders.append((e_cid, False))
            for _ in range(5):
                po = [p for p in ex.get_positions() if p.symbol == symbol and p.qty != 0]
                if po:
                    pos_opened = True
                    return po[0].qty == qty, f"posición real qty={po[0].qty} entry={po[0].entry_price} (orden {o.status})"
                sleep(1)
            return False, "la posición no aparece en el exchange: NO se asume ejecutada"
        if not step(CHECKS[4], c5):
            return rep
        entry = [p for p in ex.get_positions() if p.symbol == symbol][0].entry_price
        tick = inst.tick_size
        sl = (entry * Decimal("0.95") // tick) * tick
        tp = round_up(entry * Decimal("1.05"), tick)
        s_cid, t_cid = client_id(sid, "S"), client_id(sid, "T")

        def c6():
            o = ex.place_conditional(symbol, "SELL", "STOP_MARKET", sl, qty, s_cid)
            created_orders.append((s_cid, True))
            g = ex.get_order(symbol, s_cid, algo=True)
            return g is not None and g.status in ("NEW", "WORKING"), f"algoOrder consultado: {g.status if g else None}"
        step(CHECKS[5], c6)

        def c7():
            o = ex.place_conditional(symbol, "SELL", "TAKE_PROFIT_MARKET", tp, qty, t_cid)
            created_orders.append((t_cid, True))
            g = ex.get_order(symbol, t_cid, algo=True)
            return g is not None and g.status in ("NEW", "WORKING"), f"algoOrder consultado: {g.status if g else None}"
        step(CHECKS[6], c7)

        def c8():
            live = {o.client_id for o in ex.get_open_orders(symbol)}
            missing = {s_cid, t_cid} - live
            return not missing, f"abiertas={sorted(live)} faltan={sorted(missing)}"
        step(CHECKS[7], c8)

        def c10():
            ex2 = adapter_factory()                 # «reinicio»: instancia nueva sin memoria
            pos = [p for p in ex2.get_positions() if p.symbol == symbol and p.qty != 0]
            live = {o.client_id for o in ex2.get_open_orders(symbol)}
            ok = bool(pos) and {s_cid, t_cid} <= live
            return ok, f"posición recuperada={bool(pos)} stop/TP recuperados={sorted({s_cid, t_cid} & live)}"
        step(CHECKS[9], c10)

        def c9():
            res = [ex.cancel_order(symbol, cid, algo=a) for cid, a in created_orders if a]
            left = {o.client_id for o in ex.get_open_orders(symbol)} & {s_cid, t_cid}
            return all(res) and not left, f"canceladas={res} restantes={sorted(left)}"
        step(CHECKS[8], c9)
    except Exception as e:
        for c in CHECKS:
            if rep.rows[c]["status"] == NOT_EXECUTED:
                rep.set(c, NOT_EXECUTED, f"entorno no disponible: {type(e).__name__}: {e}")
    finally:
        if ex is not None and pos_opened:            # limpieza: nunca dejar posición/órdenes de prueba
            try:
                for cid, a in created_orders:
                    if a:
                        ex.cancel_order(symbol, cid, algo=True)
                ex.place_market(symbol, "SELL", qty, client_id(f"battery-{run}", "X"), reduce_only=True)
            except Exception as e:
                rep.rows["9_cancel_orders"]["detail"] += f" | LIMPIEZA FALLÓ, revisar Testnet manualmente: {type(e).__name__}"
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    from ..connectors.binance.rest import BinanceUSDMPublicClient
    try:
        creds = load_testnet_credentials()
    except CredentialsMissing as e:
        rep = _Report(f"credenciales Testnet ausentes: {e}")
    else:
        pub = BinanceUSDMPublicClient()
        rep = run_battery(lambda: BinanceTestnetAdapter(creds), lambda: list(pub.exchange_info().instruments), a.symbol,
                          lambda s: Decimal(str(pub.mark_price(s).mark_price)))
    out = {"executed_at": int(time.time()), "checks": rep.rows}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if a.out:
        open(a.out, "w").write(json.dumps(out, indent=2, ensure_ascii=False))
    return rep.exit_code()


if __name__ == "__main__":
    sys.exit(main())
