"""Parámetros del scanner.

TODOS son EXPERIMENTALES y configurables. Ninguno está calibrado ni demostrado como ventaja estadística.
Los supuestos de coste (comisión, slippage) son hipótesis de presupuesto, no valores observados.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

from ..data.validation import interval_ms


class ParamsError(ValueError):
    pass


# V = 0.25A + 0.20L + 0.20M + 0.15O + 0.10F + 0.10R (pesos provisionales acordados; no calibrados)
DEFAULT_WEIGHTS: Tuple[Tuple[str, float], ...] = (("A", 0.25), ("L", 0.20), ("M", 0.20), ("O", 0.15), ("F", 0.10), ("R", 0.10))
# Puntuación fija por régimen para el componente R (arbitraria, experimental, sin base estadística)
DEFAULT_REGIME_SCORES: Tuple[Tuple[str, float], ...] = (
    ("TREND_UP", 1.0), ("TREND_DOWN", 1.0), ("RANGE", 0.6), ("TRANSITION", 0.4), ("HIGH_VOLATILITY", 0.2))


@dataclass(frozen=True)
class ScannerParams:
    # --- datos ---
    interval: str = "15m"
    candle_limit: int = 300
    min_candles: int = 250
    max_candidates: int = 80            # prefiltro por volumen 24h antes de pedir velas/libro (sesgo documentado)
    depth_limit: int = 100              # niveles pedidos al snapshot de profundidad
    # --- indicadores (ventanas en velas del intervalo) ---
    atr_period: int = 14
    rv_window: int = 96
    rv_short_window: int = 24
    rvol_recent_bars: int = 4
    rvol_baseline_bars: int = 96
    momentum_bars: int = 24
    ema_fast: int = 50
    ema_slow: int = 200
    adx_period: int = 14
    slope_bars: int = 10
    # --- régimen ---
    adx_trend_min: float = 25.0
    adx_range_max: float = 20.0
    atr_ratio_high_vol: float = 2.0
    atr_ratio_window: int = 200
    # --- filtros de elegibilidad (experimentales) ---
    min_quote_volume_24h_usd: float = 20_000_000.0
    max_spread_bps: float = 8.0
    depth_band_bps: float = 10.0
    min_depth_usd: float = 50_000.0     # mínimo por lado dentro de la banda
    min_rvol: float = 0.2
    max_abs_funding: float = 0.005      # fracción por periodo de funding (0.5 %)
    max_mark_index_dev_bps: float = 100.0
    extreme_candle_atr_mult: float = 8.0
    anomaly_lookback_bars: int = 3
    # --- frescura (milisegundos) ---
    max_candle_lag_bars: float = 2.0
    max_book_age_ms: int = 15_000
    max_mark_age_ms: int = 15_000
    max_depth_age_ms: int = 30_000
    max_ticker_age_ms: int = 60_000
    max_oi_age_ms: int = 300_000
    future_tolerance_ms: int = 5_000
    # --- supuestos de coste (no observados) ---
    assumed_taker_fee_bps: float = 5.0
    assumed_slippage_bps: float = 1.0
    # --- ranking ---
    min_universe_size: int = 8          # normalizar sobre pocos instrumentos no tiene sentido estadístico
    weights: Tuple[Tuple[str, float], ...] = DEFAULT_WEIGHTS
    regime_scores: Tuple[Tuple[str, float], ...] = DEFAULT_REGIME_SCORES

    def __post_init__(self) -> None:
        interval_ms(self.interval)
        if abs(sum(w for _, w in self.weights) - 1.0) > 1e-9 or {k for k, _ in self.weights} != {"A", "L", "M", "O", "F", "R"}:
            raise ParamsError("los pesos deben cubrir A,L,M,O,F,R y sumar 1")
        need = max(self.ema_slow, self.atr_ratio_window + self.atr_period, self.rvol_baseline_bars + self.rvol_recent_bars,
                   self.rv_window + 1, self.momentum_bars + 1, 2 * self.adx_period)
        if self.min_candles <= need:
            raise ParamsError(f"min_candles debe ser > {need}")
        if self.candle_limit < self.min_candles or self.candle_limit > 1500:
            raise ParamsError("candle_limit debe estar en [min_candles, 1500]")
        if self.rv_short_window >= self.rv_window or self.adx_range_max > self.adx_trend_min:
            raise ParamsError("ventanas/umbrales de régimen incoherentes")
        if min(self.max_spread_bps, self.depth_band_bps, self.min_depth_usd, self.min_quote_volume_24h_usd) <= 0:
            raise ParamsError("umbrales de liquidez deben ser positivos")
        if self.min_universe_size < 2:
            raise ParamsError("min_universe_size >= 2")
        if {k for k, _ in self.regime_scores} != {"TREND_UP", "TREND_DOWN", "RANGE", "TRANSITION", "HIGH_VOLATILITY"}:
            raise ParamsError("regime_scores debe cubrir todos los regímenes")

    @property
    def weights_map(self) -> Dict[str, float]:
        return dict(self.weights)

    @property
    def regime_score_map(self) -> Dict[str, float]:
        return dict(self.regime_scores)

    @property
    def interval_ms(self) -> int:
        return interval_ms(self.interval)

    @property
    def bars_per_year(self) -> float:
        return 365.0 * 24 * 3600 * 1000 / self.interval_ms
