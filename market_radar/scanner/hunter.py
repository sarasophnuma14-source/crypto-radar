"""Volatility Hunter descriptivo: evalúa snapshots, puntúa y ordena. No genera señales ni dimensiona posiciones."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from typing import Dict, Optional, Sequence

from .filters import evaluate
from .models import (ExcludedInstrument, FeedStatus, InstrumentSnapshot, NoTradeReason, RankedInstrument, ScanReport,
                     ScanStatus)
from .params import ScannerParams
from .scoring import score_universe

SCORE_NOTE = "V = 0.25A + 0.20L + 0.20M + 0.15O + 0.10F + 0.10R (pesos provisionales, no calibrados)."


class VolatilityHunter:
    def __init__(self, params: Optional[ScannerParams] = None) -> None:
        self.params = params or ScannerParams()

    def _no_trade(self, reason: NoTradeReason, detail: str, now_ms: int, n: int, **kw) -> ScanReport:
        p = self.params
        return ScanReport(ScanStatus.NO_TRADE, reason, detail, now_ms, p.interval, asdict(p), (), kw.get("excluded", ()),
                          kw.get("counts", {}), kw.get("regimes", {}), n, (SCORE_NOTE,))

    def scan(self, snapshots: Sequence[InstrumentSnapshot], now_ms: int, feed: Optional[FeedStatus] = None,
             collection_error: Optional[str] = None) -> ScanReport:
        """`now_ms` se inyecta (no se lee el reloj): mismas entradas => mismo reporte."""
        p, n = self.params, len(snapshots)
        if collection_error:
            return self._no_trade(NoTradeReason.CONNECTOR_FAILURE, collection_error, now_ms, n)
        if feed is not None and not feed.entries_allowed:
            return self._no_trade(NoTradeReason.FEED_DOWN, feed.detail or "feed en tiempo real no fiable", now_ms, n)

        evals = [(s, evaluate(s, now_ms, p)) for s in sorted(snapshots, key=lambda x: x.instrument.symbol)]
        passed = [(s, e) for s, e in evals if not e.reasons]
        excluded = tuple(ExcludedInstrument(s.instrument.symbol, e.reasons, e.detail) for s, e in evals if e.reasons)
        counts: Dict[str, int] = dict(sorted(Counter(r.value for x in excluded for r in x.reasons).items()))
        if not passed:
            return self._no_trade(NoTradeReason.NO_ELIGIBLE_INSTRUMENTS, "ningún instrumento superó las validaciones",
                                  now_ms, n, excluded=excluded, counts=counts)
        regimes = dict(sorted(Counter(e.regime.label.value for _, e in passed).items()))
        if len(passed) < p.min_universe_size:
            return self._no_trade(NoTradeReason.UNIVERSE_TOO_SMALL,
                                  f"{len(passed)} instrumentos válidos < min_universe_size={p.min_universe_size}: "
                                  "la normalización robusta no es fiable", now_ms, n, excluded=excluded, counts=counts,
                                  regimes=regimes)
        scored = score_universe([e.metrics for _, e in passed], [e.regime for _, e in passed], p)
        rows = sorted(((round(v, 6), s.instrument.symbol, comp, e) for (s, e), (v, comp) in zip(passed, scored)),
                      key=lambda r: (-r[0], r[1]))
        ranking = tuple(RankedInstrument(i + 1, sym, v, {k: round(c, 6) for k, c in comp.items()}, e.metrics, e.regime, e.flags)
                        for i, (v, sym, comp, e) in enumerate(rows))
        return ScanReport(ScanStatus.OK, None, "", now_ms, p.interval, asdict(p), ranking, excluded, counts, regimes, n,
                          (SCORE_NOTE,))
