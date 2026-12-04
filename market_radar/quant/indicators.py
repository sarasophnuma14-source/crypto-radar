"""Primitivas de indicadores en Python puro (sin numpy). Causales: el valor en t solo usa datos <= t.

Implementación propia (no se importa `radar/`). Las series devueltas están alineadas con la entrada; las posiciones
sin datos suficientes valen None.
"""
from __future__ import annotations

import math
import statistics
from typing import List, Optional, Sequence

Series = List[Optional[float]]


def ema(values: Sequence[float], period: int) -> Series:
    """EMA con semilla SMA(period) en el índice period-1; alpha = 2/(period+1)."""
    if period < 1:
        raise ValueError("period >= 1")
    out: Series = [None] * len(values)
    if len(values) < period:
        return out
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    k = 2.0 / (period + 1)
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def true_range(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> List[float]:
    """TR_i para i >= 1 (el índice 0 se rellena con high-low)."""
    tr = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        pc = closes[i - 1]
        tr.append(max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc)))
    return tr


def atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> Series:
    """ATR de Wilder: semilla = media de TR_1..TR_period (índice period); luego (prev*(p-1)+TR)/p."""
    n = len(closes)
    out: Series = [None] * n
    if n <= period:
        return out
    tr = true_range(highs, lows, closes)
    prev = sum(tr[1:period + 1]) / period
    out[period] = prev
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def adx(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> Series:
    """ADX de Wilder. Primer valor en el índice 2*period-1."""
    n = len(closes)
    out: Series = [None] * n
    if n < 2 * period:
        return out
    tr = true_range(highs, lows, closes)
    pdm, mdm = [0.0] * n, [0.0] * n
    for i in range(1, n):
        up, dn = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    s_tr, s_p, s_m = sum(tr[1:period + 1]), sum(pdm[1:period + 1]), sum(mdm[1:period + 1])
    dx: List[float] = []

    def _dx(a: float, p: float, m: float) -> float:
        if a <= 0:
            return 0.0
        pdi, mdi = 100 * p / a, 100 * m / a
        den = pdi + mdi
        return 0.0 if den == 0 else 100 * abs(pdi - mdi) / den

    dx.append(_dx(s_tr, s_p, s_m))
    for i in range(period + 1, n):
        s_tr = s_tr - s_tr / period + tr[i]
        s_p = s_p - s_p / period + pdm[i]
        s_m = s_m - s_m / period + mdm[i]
        dx.append(_dx(s_tr, s_p, s_m))
    # dx[j] corresponde al índice period + j
    prev = sum(dx[:period]) / period
    out[2 * period - 1] = prev
    for j in range(period, len(dx)):
        prev = (prev * (period - 1) + dx[j]) / period
        out[period + j] = prev
    return out


def log_returns(closes: Sequence[float]) -> List[float]:
    return [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]


def stdev(values: Sequence[float]) -> Optional[float]:
    """Desviación típica muestral (ddof=1); None con menos de 2 datos."""
    return statistics.stdev(values) if len(values) >= 2 else None


def last(series: Series) -> Optional[float]:
    return series[-1] if series else None
