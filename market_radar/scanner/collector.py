"""Recolector REST: construye InstrumentSnapshot a partir de endpoints públicos de lectura. Sin credenciales.

Orden de llamadas (para que los datos de libro/mark sean los más frescos posible):
exchangeInfo, ticker 24h (todo el universo) -> prefiltro por volumen -> por símbolo: velas, profundidad, open interest ->
AL FINAL book_ticker y mark_prices (bulk). Un fallo bulk o 429/418/451 aborta TODO el escaneo (collection_error => NO_TRADE).
Un fallo por símbolo solo deja a ese símbolo con datos ausentes.
"""
from __future__ import annotations

import logging
from typing import Callable, List, Optional, Tuple

from ..connectors.binance.errors import ConnectorError, GeoRestrictedError, IpBannedError, RateLimitError
from .models import InstrumentSnapshot
from .params import ScannerParams

log = logging.getLogger("market_radar.scanner.collector")
_FATAL = (RateLimitError, IpBannedError, GeoRestrictedError)


class RestCollector:
    def __init__(self, client, params: Optional[ScannerParams] = None, clock_ms: Optional[Callable[[], int]] = None) -> None:
        self.client = client
        self.params = params or ScannerParams()
        self._clock_ms = clock_ms

    def collect(self) -> Tuple[List[InstrumentSnapshot], Optional[str]]:
        """Devuelve (snapshots, collection_error). Si hay error, la lista puede estar incompleta y NO debe usarse."""
        p, c = self.params, self.client
        try:
            info = c.exchange_info()
            tickers = {t.symbol: t for t in c.ticker_24h()}
            eligible = [i for i in info.instruments if i.eligible]
            # sesgo documentado: solo se analiza el top-N por volumen 24h (el resto no se evalúa)
            cands = sorted((i for i in eligible if i.symbol in tickers),
                           key=lambda i: (-tickers[i.symbol].quote_volume, i.symbol))[:p.max_candidates]
            per = []
            for ins in cands:
                errs, candles, depth, oi = [], (), None, None
                try:
                    candles = tuple(c.klines(ins.symbol, p.interval, p.candle_limit))
                    depth = c.depth(ins.symbol, p.depth_limit)
                    oi = c.open_interest(ins.symbol)
                except _FATAL:
                    raise
                except ConnectorError as e:
                    errs.append(f"{ins.symbol}: {type(e).__name__}: {e}")
                    log.warning("fallo por símbolo", extra={"symbol": ins.symbol})
                per.append((ins, candles, depth, oi, tuple(errs)))
            books = {b.symbol: b for b in c.book_ticker()}
            marks = {m.symbol: m for m in c.mark_prices()}
        except ConnectorError as e:
            return [], f"{type(e).__name__}: {e}"
        snaps = [InstrumentSnapshot(ins, tickers.get(ins.symbol), books.get(ins.symbol), marks.get(ins.symbol), depth, oi,
                                    candles, errs) for ins, candles, depth, oi, errs in per]
        # los instrumentos no elegibles también se reportan (con su motivo), sin pedirles datos
        seen = {s.instrument.symbol for s in snaps}
        snaps += [InstrumentSnapshot(i) for i in info.instruments if i.symbol not in seen and not i.eligible]
        return snaps, None
