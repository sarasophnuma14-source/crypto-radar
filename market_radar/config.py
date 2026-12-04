"""Configuración independiente y protegida.

BINANCE_LIVE_ENABLED:
  - sin definir -> se trata como "false";
  - "false"     -> válido;
  - cualquier otro valor ("true", "1", basura...) -> LiveTradingForbidden. No existe implementación de trading real,
    así que activarlo no es una opción soportada.
Las claves de Binance nunca se leen: este módulo no consulta BINANCE_API_KEY ni BINANCE_API_SECRET.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional
from urllib.parse import urlsplit

ENV_LIVE = "BINANCE_LIVE_ENABLED"
ALLOWED_REST_HOSTS = frozenset({"fapi.binance.com"})
ALLOWED_WS_HOSTS = frozenset({"fstream.binance.com"})
EXECUTION_MODE = "PAPER"


class LiveTradingForbidden(RuntimeError):
    """Se intentó habilitar trading real o usar un destino no permitido."""


class ConfigError(ValueError):
    pass


def assert_live_disabled(env: Optional[Mapping[str, str]] = None) -> None:
    """Falla de forma cerrada si BINANCE_LIVE_ENABLED tiene cualquier valor distinto de 'false'."""
    env = os.environ if env is None else env
    raw = env.get(ENV_LIVE)
    if raw is not None and raw.strip().lower() != "false":
        raise LiveTradingForbidden(f"{ENV_LIVE} debe ser 'false'. El trading real no está implementado ni permitido.")


@dataclass(frozen=True)
class Settings:
    rest_base_url: str = "https://fapi.binance.com"
    ws_base_url: str = "wss://fstream.binance.com"
    http_timeout_s: float = 10.0
    http_max_retries: int = 3
    weight_limit_per_min: int = 2400
    weight_budget_fraction: float = 0.6
    ws_stale_after_s: float = 30.0
    ws_max_streams: int = 200
    ws_planned_reconnect_s: float = 23 * 3600.0
    ws_queue_size: int = 10_000
    log_level: str = "INFO"

    @property
    def live_enabled(self) -> bool:
        return False

    @property
    def execution_mode(self) -> str:
        return EXECUTION_MODE

    def __post_init__(self) -> None:
        r, w = urlsplit(self.rest_base_url), urlsplit(self.ws_base_url)
        if r.scheme != "https" or r.hostname not in ALLOWED_REST_HOSTS:
            raise LiveTradingForbidden(f"REST host no permitido: {r.hostname}")
        if w.scheme != "wss" or w.hostname not in ALLOWED_WS_HOSTS:
            raise LiveTradingForbidden(f"WS host no permitido: {w.hostname}")
        if not 0 < self.weight_budget_fraction <= 1:
            raise ConfigError("weight_budget_fraction debe estar en (0, 1]")
        if self.http_timeout_s <= 0 or self.http_max_retries < 0 or self.ws_stale_after_s <= 0:
            raise ConfigError("timeouts/reintentos inválidos")
        if not 1 <= self.ws_max_streams <= 1024:
            raise ConfigError("ws_max_streams debe estar entre 1 y 1024")


_OVERRIDES = {
    "MARKET_RADAR_REST_BASE_URL": ("rest_base_url", str),
    "MARKET_RADAR_WS_BASE_URL": ("ws_base_url", str),
    "MARKET_RADAR_HTTP_TIMEOUT": ("http_timeout_s", float),
    "MARKET_RADAR_WEIGHT_BUDGET": ("weight_budget_fraction", float),
    "MARKET_RADAR_STALE_SECONDS": ("ws_stale_after_s", float),
    "MARKET_RADAR_LOG_LEVEL": ("log_level", str),
}


def load_settings(env: Optional[Mapping[str, str]] = None) -> Settings:
    env = os.environ if env is None else env
    assert_live_disabled(env)
    kw = {}
    for var, (field, cast) in _OVERRIDES.items():
        if env.get(var):
            try:
                kw[field] = cast(env[var])
            except ValueError as e:
                raise ConfigError(f"{var}: valor inválido") from e
    return Settings(**kw)
