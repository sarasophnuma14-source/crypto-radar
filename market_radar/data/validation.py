"""Validación de series de velas. Causal y sin imputación: lo inválido se reporta, nunca se rellena."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Sequence

from ..domain.models import Candle, DataValidationError

INTERVAL_MS = {"1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
               "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000, "8h": 28_800_000, "12h": 43_200_000,
               "1d": 86_400_000}


def interval_ms(interval: str) -> int:
    try:
        return INTERVAL_MS[interval]
    except KeyError:
        raise DataValidationError(f"intervalo no soportado: {interval}") from None


def validate_candle(c: Candle) -> None:
    vals = (c.open, c.high, c.low, c.close)
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals) or min(vals) <= 0:
        raise DataValidationError(f"vela con precios no finitos o no positivos: {c.symbol}@{c.open_time_ms}")
    if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
        raise DataValidationError(f"vela OHLC incoherente: {c.symbol}@{c.open_time_ms}")
    if c.volume < 0 or c.close_time_ms < c.open_time_ms:
        raise DataValidationError(f"vela con volumen/tiempos inválidos: {c.symbol}@{c.open_time_ms}")


@dataclass(frozen=True)
class SeriesReport:
    duplicates: int = 0
    out_of_order: int = 0
    gaps: int = 0
    missing_bars: int = 0
    invalid: int = 0

    @property
    def ok(self) -> bool:
        return not (self.duplicates or self.out_of_order or self.gaps or self.invalid)


def check_series(candles: Sequence[Candle]) -> SeriesReport:
    dup = ooo = gaps = missing = invalid = 0
    prev_open = None
    step = None
    for c in candles:
        step = step or interval_ms(c.interval)
        try:
            validate_candle(c)
        except DataValidationError:
            invalid += 1
        if prev_open is not None:
            if c.open_time_ms == prev_open:
                dup += 1
                continue
            if c.open_time_ms < prev_open:
                ooo += 1
                continue
            if c.open_time_ms - prev_open > step:
                gaps += 1
                missing += (c.open_time_ms - prev_open) // step - 1
        prev_open = c.open_time_ms
    return SeriesReport(dup, ooo, gaps, missing, invalid)


def closed_only(candles: Sequence[Candle]) -> List[Candle]:
    return [c for c in candles if c.closed]


def is_stale(last_ts_ms: int, now_ms: int, max_age_ms: int) -> bool:
    return now_ms - last_ts_ms > max_age_ms
