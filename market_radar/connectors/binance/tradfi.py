"""Adaptador TradFi Perps: STUB. No implementado.

Los TradFi Perps de Binance son perpetuos USDⓈ-margined sobre activos tradicionales (acciones, ETF, materias primas,
divisas) con horarios no continuos (24/5, sesiones, festivos). Antes de implementarlo hay que verificar en la
documentación oficial: cómo se identifican en exchangeInfo, calendarios/sesiones disponibles por API y la
disponibilidad para la cuenta y jurisdicción. Hasta entonces, `eligible` es False para este universo.
"""
from __future__ import annotations

from typing import List

from ...domain.models import Instrument


class TradFiNotAvailable(NotImplementedError):
    pass


class TradFiPerpsAdapter:
    available = False

    def list_instruments(self) -> List[Instrument]:
        raise TradFiNotAvailable("Adaptador TradFi Perps no implementado: pendiente de verificación oficial")

    def trading_sessions(self, symbol: str):
        raise TradFiNotAvailable("Sesiones TradFi no disponibles: no asumir mercado 24/7")
