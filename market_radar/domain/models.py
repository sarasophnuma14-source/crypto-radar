"""Modelos de dominio tipados e inmutables (solo datos de mercado en la Fase D)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Optional, Tuple


class Universe(str, Enum):
    CRYPTO_PERP = "CRYPTO_PERP"
    TRADIFI_PERP = "TRADIFI_PERP"
    DELIVERY = "DELIVERY"
    UNKNOWN = "UNKNOWN"


class DataValidationError(ValueError):
    """Dato externo malformado, incompleto o incoherente."""


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    pair: str
    contract_type: str
    status: str
    base_asset: str
    quote_asset: str
    margin_asset: str
    price_precision: Optional[int]
    quantity_precision: Optional[int]
    tick_size: Optional[Decimal]
    step_size: Optional[Decimal]
    min_qty: Optional[Decimal]
    max_qty: Optional[Decimal]
    min_notional: Optional[Decimal]
    onboard_ts_ms: Optional[int]
    delivery_ts_ms: Optional[int]
    underlying_type: Optional[str]
    universe: Universe

    @property
    def rules_complete(self) -> bool:
        """Reglas de precio/cantidad/notional conocidas y positivas. Sin ellas no se puede dimensionar ni validar."""
        vals = (self.tick_size, self.step_size, self.min_qty, self.min_notional)
        return all(v is not None and v > 0 for v in vals)

    @property
    def is_trading(self) -> bool:
        return self.status == "TRADING"

    @property
    def eligible(self) -> bool:
        """Elegible para el universo Crypto actual: perpetuo, en TRADING, con reglas completas.
        TradFi Perps no es elegible hasta implementar su adaptador (sesiones/horarios)."""
        return self.universe is Universe.CRYPTO_PERP and self.is_trading and self.rules_complete

    def rules_signature(self) -> Tuple:
        return (self.status, self.contract_type, self.tick_size, self.step_size, self.min_qty, self.max_qty,
                self.min_notional, self.price_precision, self.quantity_precision)


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    interval: str
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    trades: int
    taker_buy_base: float
    taker_buy_quote: float
    closed: bool = True


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: float
    qty: float


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    symbol: str
    last_update_id: int
    event_time_ms: Optional[int]
    bids: Tuple[BookLevel, ...]
    asks: Tuple[BookLevel, ...]


@dataclass(frozen=True, slots=True)
class BookTicker:
    symbol: str
    update_id: Optional[int]
    bid: float
    bid_qty: float
    ask: float
    ask_qty: float
    time_ms: Optional[int]


@dataclass(frozen=True, slots=True)
class MarkPrice:
    symbol: str
    mark_price: float
    index_price: Optional[float]
    funding_rate: Optional[float]
    next_funding_time_ms: Optional[int]
    time_ms: int


@dataclass(frozen=True, slots=True)
class FundingRatePoint:
    symbol: str
    funding_time_ms: int
    rate: float
    mark_price: Optional[float]


@dataclass(frozen=True, slots=True)
class OpenInterest:
    symbol: str
    open_interest: float
    time_ms: int


@dataclass(frozen=True, slots=True)
class OpenInterestPoint:
    symbol: str
    sum_open_interest: float
    sum_open_interest_value: float
    time_ms: int


@dataclass(frozen=True, slots=True)
class AggTrade:
    symbol: str
    agg_id: int
    price: float
    qty: float
    first_id: int
    last_id: int
    time_ms: int
    buyer_is_maker: bool


@dataclass(frozen=True, slots=True)
class Ticker24h:
    symbol: str
    price_change_pct: float
    last_price: float
    volume: float
    quote_volume: float
    trades: int
    open_time_ms: int
    close_time_ms: int


@dataclass(frozen=True, slots=True)
class RateLimitRule:
    rate_limit_type: str
    interval: str
    interval_num: int
    limit: int


@dataclass(frozen=True, slots=True)
class ExchangeInfo:
    server_time_ms: Optional[int]
    rate_limits: Tuple[RateLimitRule, ...]
    instruments: Tuple[Instrument, ...]
