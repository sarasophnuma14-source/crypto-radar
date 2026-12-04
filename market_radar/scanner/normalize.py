"""Normalización robusta: mediana/MAD (fallback IQR), z recortado y mapeo a [0, 1]. Determinista."""
from __future__ import annotations

import math
import statistics
from typing import List, Sequence

Z_CLIP = 3.0
MAD_TO_SIGMA = 1.4826
IQR_TO_SIGMA = 1.349


def robust_scale(values: Sequence[float]) -> List[float]:
    """z = (x - mediana) / sigma_robusto, recortado a ±3 y mapeado a (z+3)/6.

    Un valor extremo no desplaza la mediana ni el MAD, y su efecto queda acotado por el recorte.
    Si la dispersión es ~0 (todos iguales) devuelve 0.5 para todos. Valores no finitos están prohibidos.
    """
    if not values:
        return []
    if any(not math.isfinite(v) for v in values):
        raise ValueError("valores no finitos en la normalización")
    med = statistics.median(values)
    sigma = statistics.median([abs(v - med) for v in values]) * MAD_TO_SIGMA
    if sigma < 1e-12:
        q = statistics.quantiles(values, n=4, method="inclusive") if len(values) >= 2 else [0, 0, 0]
        sigma = (q[2] - q[0]) / IQR_TO_SIGMA
    if sigma < 1e-12:
        return [0.5] * len(values)
    return [(max(-Z_CLIP, min(Z_CLIP, (v - med) / sigma)) + Z_CLIP) / (2 * Z_CLIP) for v in values]
