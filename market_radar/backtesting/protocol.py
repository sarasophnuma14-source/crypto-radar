"""Protocolo de validación: configuración pre-registrada y candado del tramo OOS.

El candado `oos_lock.json` vincula el OOS a TODO lo que puede cambiar un resultado: configuración (cruda y efectiva), el hash
SHA-256 de cada archivo de datos (velas, funding, meta.json con reglas/altas/bajas), fechas efectivas, parámetros de selección y
supuestos de coste. Una vez existe el candado, cualquier ejecución (con o sin --final-oos) cuyo conjunto difiera se rechaza.
Limitación: si se borra el candado se pierde la evidencia; conviene fijar su hash fuera del repositorio (--pin-lock).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Optional

from ..risk.manager import RiskParams
from ..strategies.ema20_retest import Ema20Params
from .ema20_backtest import BacktestConfig


class OosLocked(RuntimeError):
    pass


def config_from_dict(d: Dict[str, Any]) -> BacktestConfig:
    """Solo se aceptan claves conocidas (un error tipográfico no puede pasar silenciosamente)."""
    allowed = {"strategy", "risk", "initial_equity", "max_hold_bars", "min_quote_volume_24h", "slippage_bps_by_symbol", "cost_basis"}
    extra = set(d) - allowed
    if extra:
        raise ValueError(f"claves desconocidas en la configuración: {sorted(extra)}")
    kw = {k: d[k] for k in ("initial_equity", "max_hold_bars", "min_quote_volume_24h", "slippage_bps_by_symbol") if k in d}
    cfg = BacktestConfig(strategy=Ema20Params(**d.get("strategy", {})), risk=RiskParams(**d.get("risk", {})), **kw)
    cost_basis(d, cfg)                                         # valida la declaración de costes
    return cfg


COMPONENTS = ("commission", "slippage")


def cost_basis(raw: Dict[str, Any], cfg: BacktestConfig) -> Dict[str, Dict[str, str]]:
    """Origen declarado de cada coste: ASSUMED (por defecto) o MEASURED (exige fuente y, para slippage, valores por símbolo)."""
    decl = raw.get("cost_basis") or {}
    if not isinstance(decl, dict) or set(decl) - set(COMPONENTS):
        raise ValueError(f"cost_basis solo admite {COMPONENTS}")
    out = {}
    for c in COMPONENTS:
        d = decl.get(c) or {"basis": "ASSUMED"}
        basis = d.get("basis", "ASSUMED")
        if basis not in ("ASSUMED", "MEASURED"):
            raise ValueError(f"cost_basis.{c}.basis debe ser ASSUMED o MEASURED")
        if basis == "MEASURED" and not str(d.get("source", "")).strip():
            raise ValueError(f"cost_basis.{c}: MEASURED exige 'source' (cómo y cuándo se midió)")
        if basis == "MEASURED" and c == "slippage" and not cfg.slippage_bps_by_symbol:
            raise ValueError("cost_basis.slippage MEASURED exige slippage_bps_by_symbol con valores medidos")
        out[c] = {"basis": basis, "source": str(d.get("source", "")) or "valor por defecto del código (sin medir)"}
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def data_manifest(data_dir: Path) -> Dict[str, str]:
    """SHA-256 de CADA archivo del directorio de datos (velas, funding, meta.json). Añadir/quitar/modificar cambia el manifiesto."""
    return {p.name: sha256_file(p) for p in sorted(Path(data_dir).iterdir()) if p.is_file()}


def _canon(o: Any) -> str:
    return json.dumps(o, sort_keys=True, default=str, separators=(",", ":"))


def lock_components(cfg: BacktestConfig, raw: Optional[Dict[str, Any]] = None, manifest: Optional[Dict[str, str]] = None,
                    extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"raw_config": raw or {}, "effective_config": json.loads(_canon(asdict(cfg))), "data_manifest": manifest or {},
            "extra": json.loads(_canon(extra or {}))}


def lock_hash(components: Dict[str, Any]) -> str:
    return hashlib.sha256(_canon(components).encode()).hexdigest()


def config_hash(cfg: BacktestConfig, extra: Dict[str, Any] = None) -> str:
    return hashlib.sha256(_canon({"cfg": asdict(cfg), "extra": extra or {}}).encode()).hexdigest()


def _diff(prev: Dict[str, Any], cur: Dict[str, Any]) -> list:
    out = []
    for k in ("raw_config", "effective_config", "extra"):
        if prev.get(k) != cur.get(k):
            out.append(k)
    pm, cm = prev.get("data_manifest", {}), cur.get("data_manifest", {})
    for name in sorted(set(pm) | set(cm)):
        if pm.get(name) != cm.get(name):
            out.append(f"data:{name}" + (" (nuevo)" if name not in pm else " (eliminado)" if name not in cm else " (modificado)"))
    return out


def verify_lock(lock_path: str, components: Dict[str, Any], pin: Optional[str] = None) -> Optional[str]:
    """Si existe el candado, el conjunto actual debe coincidir EXACTAMENTE; si no, OosLocked (sin mostrar resultados)."""
    if not os.path.exists(lock_path):
        if pin:
            raise OosLocked("--pin-lock indicado pero no existe el candado: no se puede verificar.")
        return None
    with open(lock_path) as f:
        prev = json.load(f)
    if pin and prev.get("lock_hash") != pin:
        raise OosLocked("el candado existente no coincide con el hash fijado (--pin-lock).")
    cur = lock_hash(components)
    if prev.get("lock_hash") != cur or lock_hash(prev.get("components", {})) != prev.get("lock_hash"):
        changed = _diff(prev.get("components", {}), components) or ["candado manipulado"]
        raise OosLocked("el OOS ya fue revelado y el conjunto de datos/configuración cambió: " + ", ".join(changed))
    return cur


def reveal_oos(lock_path: str, cfg: BacktestConfig, extra: Dict[str, Any] = None, raw: Optional[Dict[str, Any]] = None,
               manifest: Optional[Dict[str, str]] = None, pin: Optional[str] = None) -> str:
    """Registra (o verifica) el candado antes de permitir la evaluación OOS. Devuelve el hash del candado."""
    comp = lock_components(cfg, raw, manifest, extra)
    existing = verify_lock(lock_path, comp, pin)
    if existing:
        return existing
    h = lock_hash(comp)
    with open(lock_path, "w") as f:
        json.dump({"lock_hash": h, "components": comp}, f, indent=1, sort_keys=True)
    return h
