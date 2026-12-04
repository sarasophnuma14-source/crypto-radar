"""Métricas por instrumento (funciones puras sobre velas CERRADAS y snapshots). Unidades en cada campo de InstrumentMetrics."""
from __future__ import annotations

import math
import statistics
from typing import Optional, Sequence, Tuple

from ..domain.models import BookLevel, Candle, OrderBookSnapshot
from ..quant import indicators as ind
from .models import InstrumentMetrics, Regime, RegimeInfo
from .params import ScannerParams


def spread_bps(bid: float, ask: float) -> float:
    return (ask - bid) / ((ask + bid) / 2) * 1e4


def depth_in_band(snap: OrderBookSnapshot, band_bps: float) -> Tuple[float, float, bool]:
    """Notional (precio*cantidad, USDT) de cada lado dentro de ±band_bps del mid del snapshot.

    truncated=True si el último nivel pedido aún está dentro de la banda: el snapshot no la cubre y el valor es cota inferior.
    """
    bid0, ask0 = snap.bids[0].price, snap.asks[0].price
    mid = (bid0 + ask0) / 2
    lo, hi = mid * (1 - band_bps / 1e4), mid * (1 + band_bps / 1e4)
    bids = [lv for lv in snap.bids if lv.price >= lo]
    asks = [lv for lv in snap.asks if lv.price <= hi]
    truncated = len(bids) == len(snap.bids) or len(asks) == len(snap.asks)
    return sum(l.price * l.qty for l in bids), sum(l.price * l.qty for l in asks), truncated


def book_is_valid(bids: Sequence[BookLevel], asks: Sequence[BookLevel]) -> bool:
    return bool(bids and asks and bids[0].price > 0 and asks[0].price > bids[0].price
                and all(l.qty > 0 for l in list(bids) + list(asks)))


def classify_regime(candles: Sequence[Candle], p: ScannerParams) -> RegimeInfo:
    h, l, c = [x.high for x in candles], [x.low for x in candles], [x.close for x in candles]
    atr = ind.atr(h, l, c, p.atr_period)
    atr_pct = [a / cl for a, cl in zip(atr, c) if a is not None]
    window = atr_pct[-p.atr_ratio_window:]
    ratio = atr_pct[-1] / statistics.median(window)
    fast, slow = ind.ema(c, p.ema_fast), ind.ema(c, p.ema_slow)
    adx_v = ind.adx(h, l, c, p.adx_period)[-1]
    slope = (fast[-1] / fast[-1 - p.slope_bars] - 1) * 100
    gap = (fast[-1] / slow[-1] - 1) * 100
    if ratio > p.atr_ratio_high_vol:
        label = Regime.HIGH_VOLATILITY
    elif fast[-1] > slow[-1] and slope > 0 and adx_v >= p.adx_trend_min:
        label = Regime.TREND_UP
    elif fast[-1] < slow[-1] and slope < 0 and adx_v >= p.adx_trend_min:
        label = Regime.TREND_DOWN
    elif adx_v < p.adx_range_max:
        label = Regime.RANGE
    else:
        label = Regime.TRANSITION
    return RegimeInfo(label, adx_v, fast[-1], slow[-1], gap, slope, ratio)


def has_extreme_candle(candles: Sequence[Candle], p: ScannerParams) -> bool:
    """Alguna de las últimas N velas con rango > k·ATR medido ANTES de esa ventana (evita que la anomalía infle su propio ATR)."""
    h, l, c = [x.high for x in candles], [x.low for x in candles], [x.close for x in candles]
    atr = ind.atr(h, l, c, p.atr_period)
    ref = atr[-1 - p.anomaly_lookback_bars]
    return ref is not None and any(x.high - x.low > p.extreme_candle_atr_mult * ref for x in candles[-p.anomaly_lookback_bars:])


def compute_metrics(candles: Sequence[Candle], *, bid: float, ask: float, depth: OrderBookSnapshot, quote_volume_24h: float,
                    open_interest: Optional[float], mark: float, index: Optional[float], funding: Optional[float],
                    p: ScannerParams) -> InstrumentMetrics:
    h, l, c = [x.high for x in candles], [x.low for x in candles], [x.close for x in candles]
    close = c[-1]
    atr_last = ind.atr(h, l, c, p.atr_period)[-1]
    atr_pct = atr_last / close * 100
    rets = ind.log_returns(c)
    rv_long = ind.stdev(rets[-p.rv_window:])
    rv_short = ind.stdev(rets[-p.rv_short_window:])
    vol_change = (rv_short / rv_long - 1) if rv_long and rv_short is not None else None
    recent = candles[-p.rvol_recent_bars:]
    base = [x.quote_volume for x in candles[-(p.rvol_recent_bars + p.rvol_baseline_bars):-p.rvol_recent_bars]]
    base_med = statistics.median(base)
    rvol = sum(x.quote_volume for x in recent) / (p.rvol_recent_bars * base_med) if base_med > 0 else None
    minutes = p.rvol_recent_bars * p.interval_ms / 60_000
    mom = (close / c[-1 - p.momentum_bars] - 1) * 100
    bid_d, ask_d, truncated = depth_in_band(depth, p.depth_band_bps)
    tot = bid_d + ask_d
    return InstrumentMetrics(
        last_close=close, atr_pct=atr_pct, atr_bps=atr_pct * 100,
        rv_bar_pct=(rv_long or 0.0) * 100, rv_annualized_pct=(rv_long or 0.0) * math.sqrt(p.bars_per_year) * 100,
        vol_change=vol_change, rvol=rvol, trades_per_min=sum(x.trades for x in recent) / minutes,
        momentum_pct=mom, momentum_efficiency=mom / (atr_pct * math.sqrt(p.momentum_bars)),
        quote_volume_24h_usd=quote_volume_24h, spread_bps=spread_bps(bid, ask),
        depth_bid_usd=bid_d, depth_ask_usd=ask_d, depth_usd=min(bid_d, ask_d), depth_truncated=truncated,
        imbalance=(bid_d - ask_d) / tot if tot > 0 else 0.0,
        oi_notional_usd=open_interest * mark if open_interest is not None else None,
        funding_rate=funding,
        mark_index_dev_bps=(mark - index) / index * 1e4 if index else None)
