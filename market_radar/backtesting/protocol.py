"""Protocolo de validación: configuración pre-registrada y candado del tramo OOS.

El tramo fuera de muestra solo se puede revelar con una configuración CUYO HASH quede registrado en `oos_lock.json`.
Si ya existe un candado con otro hash, se rechaza: no se pueden cambiar parámetros tras haber visto el OOS.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, fields
from typing import Any, Dict, Tuple

from ..risk.manager import RiskParams
from ..strategies.ema20_retest import Ema20Params
from .ema20_backtest import BacktestConfig


class OosLocked(RuntimeError):
    pass


def config_from_dict(d: Dict[str, Any]) -> BacktestConfig:
    """Solo se aceptan claves conocidas (un error tipográfico no puede pasar silenciosamente)."""
    allowed = {"strategy", "risk", "initial_equity", "max_hold_bars", "min_quote_volume_24h", "slippage_bps_by_symbol",
               "costs_measured", "cost_source"}
    extra = set(d) - allowed
    if extra:
        raise ValueError(f"claves desconocidas en la configuración: {sorted(extra)}")
    kw = {k: d[k] for k in ("initial_equity", "max_hold_bars", "min_quote_volume_24h", "slippage_bps_by_symbol") if k in d}
    return BacktestConfig(strategy=Ema20Params(**d.get("strategy", {})), risk=RiskParams(**d.get("risk", {})), **kw)


def config_hash(cfg: BacktestConfig, extra: Dict[str, Any] = None) -> str:
    blob = json.dumps({"cfg": asdict(cfg), "extra": extra or {}}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def reveal_oos(lock_path: str, cfg: BacktestConfig, extra: Dict[str, Any] = None) -> str:
    """Registra (o verifica) el hash antes de permitir la evaluación OOS. Devuelve el hash."""
    h = config_hash(cfg, extra)
    if os.path.exists(lock_path):
        with open(lock_path) as f:
            prev = json.load(f)["config_hash"]
        if prev != h:
            raise OosLocked("El OOS ya fue revelado con otra configuración: no se permite re-evaluar con parámetros modificados.")
    else:
        with open(lock_path, "w") as f:
            json.dump({"config_hash": h}, f)
    return h
