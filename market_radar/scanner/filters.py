"""Evaluación de un snapshot: validación de datos/timestamps, filtros de elegibilidad y cálculo de métricas.

Regla de oro: cualquier dato ausente, inválido, futuro u obsoleto EXCLUYE al instrumento con motivo explícito.
No se imputa ni se rellena nada.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from ..data.validation import check_series, closed_only
from .metrics import book_is_valid, classify_regime, compute_metrics, has_extreme_candle
from .models import ExclusionReason as X, InstrumentMetrics, InstrumentSnapshot, RegimeInfo
from .params import ScannerParams


@dataclass(frozen=True)
class Evaluation:
    reasons: Tuple[X, ...]
    detail: Tuple[str, ...]
    metrics: Optional[InstrumentMetrics] = None
    regime: Optional[RegimeInfo] = None
    flags: Tuple[str, ...] = ()


def _check_ts(name: str, ts: Optional[int], max_age: int, now: int, p: ScannerParams, stale: X,
              reasons: List[X], detail: List[str]) -> None:
    if ts is None:
        reasons.append(X.TIMESTAMP_MISSING); detail.append(f"{name}: sin timestamp")
    elif ts > now + p.future_tolerance_ms:
        reasons.append(X.TIMESTAMP_FUTURE); detail.append(f"{name}: timestamp {ts - now} ms en el futuro")
    elif now - ts > max_age:
        reasons.append(stale); detail.append(f"{name}: antigüedad {now - ts} ms > {max_age} ms")


def evaluate(s: InstrumentSnapshot, now_ms: int, p: ScannerParams) -> Evaluation:
    reasons: List[X] = []
    detail: List[str] = []
    flags: List[str] = []
    if not s.instrument.eligible:
        return Evaluation((X.NOT_ELIGIBLE_INSTRUMENT,), (f"{s.instrument.symbol}: {s.instrument.universe.value}/{s.instrument.status}"
                                                          f"/reglas_completas={s.instrument.rules_complete}",))
    if s.errors:
        return Evaluation((X.COLLECTION_ERROR,), tuple(s.errors))

    for name, obj, miss in (("ticker", s.ticker, X.MISSING_TICKER), ("book", s.book, X.MISSING_BOOK),
                            ("mark", s.mark, X.MISSING_MARK), ("depth", s.depth, X.MISSING_DEPTH)):
        if obj is None:
            reasons.append(miss); detail.append(f"{name}: ausente")
    if not s.candles:
        reasons.append(X.MISSING_CANDLES); detail.append("velas: ausentes")
    if reasons:
        return Evaluation(tuple(reasons), tuple(detail))

    # velas: la vela en formación se descarta y nunca se trata como cerrada
    closed = closed_only(s.candles)
    if len(closed) < len(s.candles):
        flags.append("OPEN_CANDLE_DROPPED")
    if len(closed) < p.min_candles:
        return Evaluation((X.INSUFFICIENT_HISTORY,), (f"velas cerradas {len(closed)} < {p.min_candles}",))
    closed = closed[-p.candle_limit:]
    rep = check_series(closed)
    if any(c.interval != p.interval for c in closed):
        reasons.append(X.INVALID_CANDLE_SERIES); detail.append(f"intervalo distinto de {p.interval}")
    if not rep.ok:
        reasons.append(X.INVALID_CANDLE_SERIES)
        detail.append(f"serie: dup={rep.duplicates} desorden={rep.out_of_order} huecos={rep.gaps} inválidas={rep.invalid}")
    if reasons:
        return Evaluation(tuple(dict.fromkeys(reasons)), tuple(detail))
    last_close = closed[-1].close_time_ms
    if last_close >= now_ms:   # marcada como cerrada pero su cierre aún no ha ocurrido: dato incoherente
        reasons.append(X.TIMESTAMP_FUTURE); detail.append("vela 'cerrada' con close_time >= ahora")
    elif now_ms - last_close > p.max_candle_lag_bars * p.interval_ms:
        reasons.append(X.STALE_CANDLES); detail.append(f"última vela cerrada hace {now_ms - last_close} ms")

    _check_ts("ticker", s.ticker.close_time_ms, p.max_ticker_age_ms, now_ms, p, X.STALE_TICKER, reasons, detail)
    _check_ts("book", s.book.time_ms, p.max_book_age_ms, now_ms, p, X.STALE_BOOK, reasons, detail)
    _check_ts("mark", s.mark.time_ms, p.max_mark_age_ms, now_ms, p, X.STALE_MARK, reasons, detail)
    _check_ts("depth", s.depth.event_time_ms, p.max_depth_age_ms, now_ms, p, X.STALE_DEPTH, reasons, detail)
    b = s.book
    if not (b.bid > 0 and b.ask > b.bid):
        reasons.append(X.INVALID_BOOK); detail.append(f"book cruzado/inválido bid={b.bid} ask={b.ask}")
    if not book_is_valid(s.depth.bids, s.depth.asks):
        reasons.append(X.INVALID_BOOK); detail.append("profundidad vacía, cruzada o con cantidades no positivas")
    if reasons:
        return Evaluation(tuple(dict.fromkeys(reasons)), tuple(detail))

    # open interest: opcional; ausente o antiguo solo genera flag (O = 0, sin imputar)
    oi = s.open_interest
    if oi is None:
        flags.append("OI_MISSING")
    elif oi.time_ms > now_ms + p.future_tolerance_ms or now_ms - oi.time_ms > p.max_oi_age_ms or oi.open_interest < 0:
        flags.append("OI_UNUSABLE"); oi = None
    if s.mark.funding_rate is None:
        flags.append("FUNDING_MISSING")

    m = compute_metrics(closed, bid=b.bid, ask=b.ask, depth=s.depth, quote_volume_24h=s.ticker.quote_volume,
                        open_interest=oi.open_interest if oi else None, mark=s.mark.mark_price, index=s.mark.index_price,
                        funding=s.mark.funding_rate, p=p)
    if m.depth_truncated:
        flags.append("DEPTH_TRUNCATED_LOWER_BOUND")
    if m.mark_index_dev_bps is None:
        flags.append("INDEX_MISSING")

    if m.quote_volume_24h_usd < p.min_quote_volume_24h_usd:
        reasons.append(X.LOW_QUOTE_VOLUME); detail.append(f"qv24h {m.quote_volume_24h_usd:.0f} < {p.min_quote_volume_24h_usd:.0f}")
    if m.spread_bps > p.max_spread_bps:
        reasons.append(X.WIDE_SPREAD); detail.append(f"spread {m.spread_bps:.2f} bps > {p.max_spread_bps}")
    if m.depth_usd < p.min_depth_usd:
        reasons.append(X.THIN_DEPTH); detail.append(f"profundidad {m.depth_usd:.0f} USD < {p.min_depth_usd:.0f}")
    if m.rvol is None or m.rvol < p.min_rvol:
        reasons.append(X.LOW_ACTIVITY); detail.append(f"rvol {m.rvol} < {p.min_rvol}")
    if m.funding_rate is not None and abs(m.funding_rate) > p.max_abs_funding:
        reasons.append(X.EXTREME_FUNDING); detail.append(f"|funding| {abs(m.funding_rate):.5f} > {p.max_abs_funding}")
    if m.mark_index_dev_bps is not None and abs(m.mark_index_dev_bps) > p.max_mark_index_dev_bps:
        reasons.append(X.MARK_INDEX_DEVIATION); detail.append(f"mark-index {m.mark_index_dev_bps:.1f} bps")
    if has_extreme_candle(closed, p):
        reasons.append(X.EXTREME_CANDLE); detail.append(f"vela con rango > {p.extreme_candle_atr_mult}×ATR en las últimas {p.anomaly_lookback_bars}")
    if reasons:
        return Evaluation(tuple(reasons), tuple(detail), metrics=m)
    return Evaluation((), (), metrics=m, regime=classify_regime(closed, p), flags=tuple(flags))
