"""V = 0.25A + 0.20L + 0.20M + 0.15O + 0.10F + 0.10R. Pesos PROVISIONALES: no calibrados ni demostrados rentables.

Cada componente está en [0,1]. A, L, M, O, F se normalizan de forma robusta sobre el universo que superó los filtros;
R es un mapa fijo experimental. O o F ausentes => componente 0 (sin imputar) y flag en el instrumento.
"""
from __future__ import annotations

import math
from typing import Dict, List, Sequence

from .models import InstrumentMetrics, RegimeInfo
from .normalize import robust_scale
from .params import ScannerParams


def raw_components(m: InstrumentMetrics, p: ScannerParams) -> Dict[str, float]:
    cost = m.spread_bps + 2 * p.assumed_taker_fee_bps + p.assumed_slippage_bps
    return {
        "A": m.atr_bps / cost,                                   # movimiento típico / coste de ida y vuelta [adim.]
        "L_vol": math.log(m.quote_volume_24h_usd),
        "L_depth": math.log(max(m.depth_usd, 1.0)),
        "L_spread": -math.log(max(m.spread_bps, 1e-3)),
        "M": abs(m.momentum_efficiency),
    }


def score_universe(metrics: Sequence[InstrumentMetrics], regimes: Sequence[RegimeInfo], p: ScannerParams):
    """Devuelve (score, componentes) por instrumento, en el mismo orden de entrada."""
    n = len(metrics)
    raws = [raw_components(m, p) for m in metrics]
    col = lambda k: robust_scale([r[k] for r in raws])
    a, lv, ld, ls, mo = col("A"), col("L_vol"), col("L_depth"), col("L_spread"), col("M")
    o = [0.0] * n
    f = [0.0] * n
    oi_idx = [i for i, m in enumerate(metrics) if m.oi_notional_usd is not None and m.oi_notional_usd > 0]
    for i, v in zip(oi_idx, robust_scale([math.log(metrics[i].oi_notional_usd) for i in oi_idx])):
        o[i] = v
    f_idx = [i for i, m in enumerate(metrics) if m.funding_rate is not None]
    for i, v in zip(f_idx, robust_scale([-abs(metrics[i].funding_rate) for i in f_idx])):
        f[i] = v
    w, rs = p.weights_map, p.regime_score_map
    out: List = []
    for i in range(n):
        comp = {"A": a[i], "L": (lv[i] + ld[i] + ls[i]) / 3, "M": mo[i], "O": o[i], "F": f[i], "R": rs[regimes[i].label.value]}
        out.append((sum(w[k] * comp[k] for k in w), comp))
    return out
