"""Arranque del EMA20 Retest Bot. SOLO Testnet: no existe modo producción (ver execution/guard.py).

  python -m market_radar.runtime.run_bot --check      # muestra el estado de la barrera y las credenciales (sin red)
  python -m market_radar.runtime.run_bot --testnet    # requiere BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from ..config import LiveTradingForbidden, assert_live_disabled
from ..connectors.binance.rest import BinanceUSDMPublicClient
from ..execution.adapter import ALGO_RECONCILIATION_VALIDATED, BinanceTestnetAdapter
from ..execution.credentials import CredentialsMissing, ENV_TESTNET_KEY, ENV_TESTNET_SECRET, load_testnet_credentials
from ..persistence import AuditStore
from .bot import Ema20Bot


def status() -> dict:
    try:
        assert_live_disabled()
        live_blocked = True
    except LiveTradingForbidden:
        live_blocked = False
    return {"live_trading_blocked": live_blocked, "BINANCE_LIVE_ENABLED": os.environ.get("BINANCE_LIVE_ENABLED", "<unset>"),
            "testnet_credentials_present": bool(os.environ.get(ENV_TESTNET_KEY) and os.environ.get(ENV_TESTNET_SECRET))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--testnet", action="store_true")
    ap.add_argument("--db", default="ema20_bot.sqlite3")
    a = ap.parse_args(argv)
    st = status()
    print(st)
    if not st["live_trading_blocked"]:
        print("ABORTADO: BINANCE_LIVE_ENABLED tiene un valor distinto de 'false'.", file=sys.stderr)
        return 2
    if a.check or not a.testnet:
        return 0
    try:
        creds = load_testnet_credentials()
    except CredentialsMissing as e:
        print(f"ABORTADO: {e}", file=sys.stderr)
        return 3
    if not ALGO_RECONCILIATION_VALIDATED:
        print("ABORTADO: la reconciliación de órdenes Algo disparadas (clientAlgoId/algoId/actualOrderId) no está validada "
              "contra Testnet; el modo operativo permanece bloqueado.", file=sys.stderr)
        return 6
    bot = Ema20Bot(BinanceUSDMPublicClient(), BinanceTestnetAdapter(creds), AuditStore(a.db))
    asyncio.run(bot.run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
