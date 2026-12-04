"""Modelos del scanner: entradas, resultados y reporte."""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional, Tuple

from ..domain.models import BookTicker, Candle, Instrument, MarkPrice, OpenInterest, OrderBookSnapshot, Ticker24h

EXPERIMENTAL_NOTICE = ("Ranking DESCRIPTIVO de condiciones de mercado. No es una señal, ni una predicción de rentabilidad, "
                       "ni evidencia de ventaja estadística. Umbrales y pesos son experimentales y no están calibrados.")


class ScanStatus(str, Enum):
    OK = "OK"
    NO_TRADE = "NO_TRADE"


class NoTradeReason(str, Enum):
    CONNECTOR_FAILURE = "CONNECTOR_FAILURE"
    FEED_DOWN = "FEED_DOWN"
    NO_ELIGIBLE_INSTRUMENTS = "NO_ELIGIBLE_INSTRUMENTS"
    UNIVERSE_TOO_SMALL = "UNIVERSE_TOO_SMALL"


class Regime(str, Enum):
    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGE = "RANGE"
    TRANSITION = "TRANSITION"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"


class ExclusionReason(str, Enum):
    NOT_ELIGIBLE_INSTRUMENT = "NOT_ELIGIBLE_INSTRUMENT"
    COLLECTION_ERROR = "COLLECTION_ERROR"
    MISSING_TICKER = "MISSING_TICKER"
    MISSING_BOOK = "MISSING_BOOK"
    MISSING_MARK = "MISSING_MARK"
    MISSING_DEPTH = "MISSING_DEPTH"
    MISSING_CANDLES = "MISSING_CANDLES"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    INVALID_CANDLE_SERIES = "INVALID_CANDLE_SERIES"
    TIMESTAMP_MISSING = "TIMESTAMP_MISSING"
    TIMESTAMP_FUTURE = "TIMESTAMP_FUTURE"
    STALE_CANDLES = "STALE_CANDLES"
    STALE_BOOK = "STALE_BOOK"
    STALE_MARK = "STALE_MARK"
    STALE_DEPTH = "STALE_DEPTH"
    STALE_TICKER = "STALE_TICKER"
    INVALID_BOOK = "INVALID_BOOK"
    LOW_QUOTE_VOLUME = "LOW_QUOTE_VOLUME"
    WIDE_SPREAD = "WIDE_SPREAD"
    THIN_DEPTH = "THIN_DEPTH"
    LOW_ACTIVITY = "LOW_ACTIVITY"
    EXTREME_FUNDING = "EXTREME_FUNDING"
    MARK_INDEX_DEVIATION = "MARK_INDEX_DEVIATION"
    EXTREME_CANDLE = "EXTREME_CANDLE"


@dataclass(frozen=True)
class FeedStatus:
    """Estado del feed en tiempo real (p. ej. MarketStream.entries_allowed). Si no permite entradas -> NO_TRADE."""
    entries_allowed: bool
    detail: str = ""


@dataclass(frozen=True)
class InstrumentSnapshot:
    """Todo lo recolectado para un instrumento. Cualquier campo puede faltar: el scanner lo trata como dato ausente."""
    instrument: Instrument
    ticker: Optional[Ticker24h] = None
    book: Optional[BookTicker] = None
    mark: Optional[MarkPrice] = None
    depth: Optional[OrderBookSnapshot] = None
    open_interest: Optional[OpenInterest] = None
    candles: Tuple[Candle, ...] = ()
    errors: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RegimeInfo:
    label: Regime
    adx: float
    ema_fast: float
    ema_slow: float
    ema_gap_pct: float
    slope_pct: float
    atr_ratio: float


@dataclass(frozen=True)
class InstrumentMetrics:
    last_close: float
    # volatilidad
    atr_pct: float                 # ATR/close * 100  [%]
    atr_bps: float                 # ATR/close * 1e4  [bps]
    rv_bar_pct: float              # desv. típica de log-retornos por vela * 100 [%]
    rv_annualized_pct: float       # rv_bar * sqrt(velas/año) * 100 [%]
    vol_change: Optional[float]    # rv_corta / rv_larga - 1 [adimensional]
    # actividad (distinta de liquidez y de volatilidad)
    rvol: Optional[float]          # volumen reciente / mediana histórica [adimensional]
    trades_per_min: float          # transacciones por minuto en las velas recientes
    # momentum
    momentum_pct: float            # variación porcentual en momentum_bars [%]
    momentum_efficiency: float     # momentum_pct / (atr_pct * sqrt(n)) con signo [adimensional]
    # liquidez
    quote_volume_24h_usd: float
    spread_bps: float
    depth_bid_usd: float
    depth_ask_usd: float
    depth_usd: float               # min(bid, ask) dentro de la banda
    depth_truncated: bool          # True: el snapshot no cubre toda la banda -> profundidad es cota inferior
    imbalance: float               # (bid-ask)/(bid+ask) en [-1, 1]; descriptivo, NO direccional
    # derivados
    oi_notional_usd: Optional[float]
    funding_rate: Optional[float]
    mark_index_dev_bps: Optional[float]


@dataclass(frozen=True)
class RankedInstrument:
    rank: int
    symbol: str
    score: float                           # V en [0, 1]
    components: Dict[str, float]           # A, L, M, O, F, R en [0, 1]
    metrics: InstrumentMetrics
    regime: RegimeInfo
    flags: Tuple[str, ...]
    verdict: str = "CANDIDATE"             # pasa el scanner; NO es una señal de entrada


@dataclass(frozen=True)
class ExcludedInstrument:
    symbol: str
    reasons: Tuple[ExclusionReason, ...]
    detail: Tuple[str, ...] = ()
    verdict: str = "NO_TRADE"


@dataclass(frozen=True)
class ScanReport:
    status: ScanStatus
    no_trade_reason: Optional[NoTradeReason]
    detail: str
    scan_time_ms: int
    interval: str
    params: Dict[str, Any]
    ranking: Tuple[RankedInstrument, ...]
    excluded: Tuple[ExcludedInstrument, ...]
    excluded_counts: Dict[str, int]
    regime_breakdown: Dict[str, int]
    input_count: int
    notes: Tuple[str, ...] = ()
    notice: str = EXPERIMENTAL_NOTICE

    def to_dict(self) -> Dict[str, Any]:
        return _rounded(json.loads(json.dumps(asdict(self), default=_enum_default)))

    def digest(self) -> str:
        """Huella determinista (uuid5 sobre el JSON canónico; solo reproducibilidad, no criptografía)."""
        blob = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return str(uuid.uuid5(uuid.NAMESPACE_OID, blob))


def _enum_default(o: Any) -> Any:
    if isinstance(o, Enum):
        return o.value
    raise TypeError(type(o))


def _rounded(o: Any, nd: int = 6) -> Any:
    if isinstance(o, float):
        return round(o, nd)
    if isinstance(o, dict):
        return {k: _rounded(v, nd) for k, v in o.items()}
    if isinstance(o, list):
        return [_rounded(v, nd) for v in o]
    return o
