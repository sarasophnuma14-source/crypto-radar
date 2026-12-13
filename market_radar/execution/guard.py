"""Barrera CENTRALIZADA contra trading real. Toda salida de órdenes pasa por `assert_order_allowed`.

Reglas (fallo cerrado, sin interruptor):
  * El entorno LIVE se rechaza SIEMPRE. No existe parámetro, variable de entorno ni argumento que lo habilite.
  * BINANCE_LIVE_ENABLED ausente = bloqueado (valor correcto 'false'); cualquier otro valor aborta con LiveTradingForbidden.
  * TESTNET solo con hosts de la lista blanca de testnet; los hosts de producción nunca reciben peticiones firmadas.
  * PAPER no tiene red.
Habilitar producción exige un procedimiento de liberación independiente (ver docs/market-radar/ema20-retest-security.md) que
implica CAMBIAR ESTE CÓDIGO en una revisión aparte: no es una opción de configuración.
"""
from __future__ import annotations

from enum import Enum
from typing import Mapping, Optional
from urllib.parse import urlsplit

from ..config import LiveTradingForbidden, assert_live_disabled

TESTNET_REST_HOSTS = frozenset({"testnet.binancefuture.com"})
PRODUCTION_HOSTS = frozenset({"fapi.binance.com", "fapi1.binance.com", "fapi2.binance.com", "fapi3.binance.com",
                              "fapi-mm.binance.com", "dapi.binance.com", "api.binance.com"})


class Environment(str, Enum):
    PAPER = "PAPER"
    TESTNET = "TESTNET"
    LIVE = "LIVE"       # existe solo para poder ser rechazado explícitamente


def assert_order_allowed(env: Environment, base_url: Optional[str] = None, os_env: Optional[Mapping[str, str]] = None) -> None:
    assert_live_disabled(os_env)
    if env is Environment.LIVE or env not in (Environment.PAPER, Environment.TESTNET):
        raise LiveTradingForbidden("Órdenes en producción bloqueadas de forma permanente en este código.")
    if env is Environment.PAPER:
        return
    host = urlsplit(base_url or "").hostname
    if host in PRODUCTION_HOSTS or host not in TESTNET_REST_HOSTS:
        raise LiveTradingForbidden(f"Host no permitido para órdenes (solo testnet): {host}")
    if urlsplit(base_url).scheme != "https":
        raise LiveTradingForbidden("Testnet exige https")
