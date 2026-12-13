"""Descubrimiento dinámico del universo: TODOS los perpetuos USDT elegibles (sin tope top-N silencioso)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from ..domain.models import BookTicker, Instrument, Ticker24h


@dataclass(frozen=True)
class UniverseParams:
    min_quote_volume_24h_usd: float = 10_000_000.0   # experimental, configurable
    max_spread_bps: float = 5.0                      # experimental, configurable
    max_symbols: Optional[int] = None                # None = sin tope. Si se fija, se REGISTRA lo excluido por el tope


@dataclass
class UniverseResult:
    symbols: List[str]
    excluded: Dict[str, str] = field(default_factory=dict)       # símbolo -> motivo
    reason_counts: Dict[str, int] = field(default_factory=dict)


def select_universe(instruments: Iterable[Instrument], tickers: Iterable[Ticker24h], books: Iterable[BookTicker],
                    p: UniverseParams = UniverseParams()) -> UniverseResult:
    tmap = {t.symbol: t for t in tickers}
    bmap = {b.symbol: b for b in books}
    ok: List[tuple] = []
    excluded: Dict[str, str] = {}
    for i in instruments:
        s = i.symbol
        if i.quote_asset != "USDT":
            reason = "NOT_USDT"
        elif i.contract_type != "PERPETUAL":
            reason = "NOT_PERPETUAL"
        elif not i.is_trading:
            reason = f"STATUS_{i.status}"
        elif not i.rules_complete:
            reason = "INCOMPLETE_RULES"
        elif i.universe.value != "CRYPTO_PERP":
            reason = f"UNIVERSE_{i.universe.value}"
        elif s not in tmap:
            reason = "NO_TICKER"
        elif tmap[s].quote_volume < p.min_quote_volume_24h_usd:
            reason = "LOW_VOLUME"
        elif s not in bmap or not (0 < bmap[s].bid < bmap[s].ask):
            reason = "NO_VALID_BOOK"
        elif (bmap[s].ask - bmap[s].bid) / ((bmap[s].ask + bmap[s].bid) / 2) * 1e4 > p.max_spread_bps:
            reason = "WIDE_SPREAD"
        else:
            ok.append((tmap[s].quote_volume, s))
            continue
        excluded[s] = reason
    ok.sort(reverse=True)
    syms = [s for _, s in ok]
    if p.max_symbols is not None and len(syms) > p.max_symbols:
        for s in syms[p.max_symbols:]:
            excluded[s] = "CAP_MAX_SYMBOLS"
        syms = syms[:p.max_symbols]
    counts: Dict[str, int] = {}
    for r in excluded.values():
        counts[r] = counts.get(r, 0) + 1
    return UniverseResult(sorted(syms), excluded, counts)
