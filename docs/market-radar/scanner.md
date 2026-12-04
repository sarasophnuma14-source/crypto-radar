# Scanner de mercado (Fase E1)

**Alcance:** clasificación DESCRIPTIVA de contratos USDⓈ-M según liquidez, actividad, volatilidad y régimen.
No genera señales, no dimensiona posiciones, no ejecuta. Solo usa los conectores públicos de lectura.

> El ranking describe condiciones de mercado. **No es una predicción de rentabilidad ni evidencia de ventaja estadística.**
> Todos los umbrales y pesos son **experimentales, no calibrados**. Los supuestos de coste (comisión, slippage) son hipótesis, no datos observados.

## Flujo de datos

```
BinanceUSDMPublicClient (REST, solo GET)
   exchangeInfo, ticker/24hr ─► prefiltro top-N por volumen 24h (N=80)
   por símbolo: klines, depth, openInterest
   AL FINAL (más frescos): bookTicker, premiumIndex (mark/index/funding)
        │  RestCollector  → List[InstrumentSnapshot] (+ collection_error)
        ▼
 VolatilityHunter.scan(snapshots, now_ms, feed: FeedStatus?, collection_error?)
   1. collection_error  → NO_TRADE / CONNECTOR_FAILURE (sin ranking)
   2. feed.entries_allowed == False → NO_TRADE / FEED_DOWN (sin ranking)
   3. filters.evaluate por instrumento (validación → filtros → métricas → régimen)
   4. 0 válidos → NO_TRADE / NO_ELIGIBLE_INSTRUMENTS; < min_universe_size → NO_TRADE / UNIVERSE_TOO_SMALL
   5. scoring.score_universe (normalización robusta) → ranking ordenado por (-V, símbolo)
        ▼
 ScanReport (ranking, excluidos con motivos, regímenes, params, digest)
```

`now_ms` se inyecta (no se lee el reloj): mismos datos + mismos parámetros ⇒ mismo reporte y mismo `digest()`
(uuid5 del JSON canónico con floats a 6 decimales; no es criptografía). El orden de entrada no afecta al resultado.

Archivos: `scanner/{params,models,metrics,normalize,filters,scoring,hunter,collector}.py`, `quant/indicators.py`.

## Reglas de integridad de datos

- Un instrumento solo entra al ranking si supera TODAS las validaciones; cualquier dato ausente se excluye con motivo explícito. Nada se imputa.
- Velas: la vela en formación (`closed=False`) se descarta (flag `OPEN_CANDLE_DROPPED`) y nunca se usa como cerrada. Una vela marcada cerrada con `close_time >= ahora` → `TIMESTAMP_FUTURE`.
- Serie de velas con duplicados, desorden, huecos, OHLC incoherente o intervalo distinto → `INVALID_CANDLE_SERIES` (no se repara).
- Timestamps: ausente → `TIMESTAMP_MISSING`; > tolerancia en el futuro → `TIMESTAMP_FUTURE`; antiguo → `STALE_*`.
- Open interest ausente/antiguo: no excluye; componente O = 0 y flag `OI_MISSING`/`OI_UNUSABLE`. Funding ausente: F = 0, flag `FUNDING_MISSING`.
- Fallo del WebSocket: el scanner recibe `FeedStatus(entries_allowed=False)` (p. ej. de `MarketStream.entries_allowed`) y devuelve NO_TRADE sin ranking.
- NO TRADE es un resultado válido de primer nivel; el veredicto por instrumento aprobado es `CANDIDATE` (no es una señal).

## Liquidez, actividad y volatilidad (conceptos separados)

| Concepto | Métricas | Uso |
|---|---|---|
| Liquidez | `quote_volume_24h`, `spread_bps`, `depth_usd` | filtros + componente L |
| Actividad | `rvol`, `trades_per_min` | filtro (`min_rvol`) e informativo; NO entra en V |
| Volatilidad | `atr_pct`, `rv_*`, `vol_change` | componente A (neta de costes) |

## Fórmulas y unidades

| Métrica | Fórmula | Unidad |
|---|---|---|
| `atr_pct` | ATR(14, Wilder)/close·100 (velas cerradas) | % |
| `atr_bps` | ATR/close·1e4 | bps |
| `rv_bar_pct` | desv. típica muestral de log-retornos por vela (96 velas)·100 | % por vela |
| `rv_annualized_pct` | rv_bar·√(velas por año)·100 (año de 365 días) | % anual |
| `vol_change` | rv(24 velas)/rv(96 velas) − 1 | adimensional |
| `rvol` | Σ qv de las últimas 4 velas / (4·mediana qv de las 96 previas) | adimensional |
| `trades_per_min` | Σ nº de trades de las últimas 4 velas / minutos | trades/min |
| `momentum_pct` | (close/close[−24] − 1)·100 | % |
| `momentum_efficiency` | momentum_pct/(atr_pct·√24), con signo | adimensional |
| `spread_bps` | (ask − bid)/mid·1e4 (bookTicker) | bps |
| `depth_bid/ask_usd` | Σ precio·cantidad de niveles dentro de ±10 bps del mid del snapshot de profundidad | USDT |
| `depth_usd` | mín(bid, ask) | USDT |
| `depth_truncated` | el snapshot (100 niveles) no cubre la banda ⇒ la profundidad es cota inferior | bool |
| `imbalance` | (bid − ask)/(bid + ask) de la profundidad en banda. Descriptivo, **no direccional** | [−1, 1] |
| `oi_notional_usd` | openInterest·mark (se asume openInterest en unidades del activo base; sin verificar contra Binance) | USDT |
| `funding_rate` | lastFundingRate de premiumIndex | fracción por periodo |
| `mark_index_dev_bps` | (mark − index)/index·1e4 | bps |

### Régimen (intervalo 15m, EMA/ADX de Wilder, umbrales experimentales)
1. `HIGH_VOLATILITY` si ATR%/mediana(ATR% de las últimas 200 velas) > 2.0.
2. `TREND_UP` si EMA50 > EMA200, pendiente EMA50 (10 velas) > 0 y ADX(14) ≥ 25. `TREND_DOWN`: simétrico.
3. `RANGE` si ADX < 20. En otro caso `TRANSITION`.

### Score V (provisional)
`V = 0.25·A + 0.20·L + 0.20·M + 0.15·O + 0.10·F + 0.10·R`, cada componente en [0, 1]; pesos sin calibrar.

| Comp. | Definición |
|---|---|
| A | normalizado robusto de `atr_bps/(spread_bps + 2·fee + slippage)`, con fee = 5 bps y slippage = 1 bps (**supuestos no observados**) |
| L | media de normalizados de `ln(qv24h)`, `ln(depth_usd)`, `−ln(spread_bps)` |
| M | normalizado de `|momentum_efficiency|` (fuerza del movimiento, sin dirección) |
| O | normalizado de `ln(oi_notional)`; 0 si falta |
| F | normalizado de `−|funding|`; 0 si falta |
| R | mapa fijo arbitrario: TREND 1.0, RANGE 0.6, TRANSITION 0.4, HIGH_VOLATILITY 0.2 |

**Normalización robusta:** z = (x − mediana)/(1.4826·MAD) (fallback IQR/1.349, o 0.5 si dispersión ≈ 0), recorte a ±3, mapeo (z+3)/6.
Un valor extremo queda acotado y no desplaza mediana/MAD (probado en tests). Se normaliza sobre el universo que superó los filtros; requiere `min_universe_size` = 8.

## Umbrales experimentales por defecto (`ScannerParams`)
qv24h ≥ 20 M USDT · spread ≤ 8 bps · profundidad ≥ 50 k USD por lado en ±10 bps · rvol ≥ 0.2 · |funding| ≤ 0.5 % · |mark−index| ≤ 100 bps ·
vela extrema: rango > 8×ATR (medido antes de la ventana) en las últimas 3 velas · retraso máx. de vela 2 barras ·
edad máx.: book/mark 15 s, depth 30 s, ticker 60 s, OI 300 s (solo flag) · tolerancia de reloj futuro 5 s · historial mínimo 250 velas.
`ScannerParams.__post_init__` valida coherencia (pesos suman 1, ventanas, rangos).

## Motivos de exclusión
`NOT_ELIGIBLE_INSTRUMENT, COLLECTION_ERROR, MISSING_{TICKER,BOOK,MARK,DEPTH,CANDLES}, INSUFFICIENT_HISTORY, INVALID_CANDLE_SERIES,
TIMESTAMP_{MISSING,FUTURE}, STALE_{CANDLES,BOOK,MARK,DEPTH,TICKER}, INVALID_BOOK, LOW_QUOTE_VOLUME, WIDE_SPREAD, THIN_DEPTH,
LOW_ACTIVITY, EXTREME_FUNDING, MARK_INDEX_DEVIATION, EXTREME_CANDLE`.
Un instrumento puede acumular varios motivos de los filtros de liquidez/actividad/anomalía; los fallos de datos devuelven antes.

## Limitaciones conocidas
- **Nada se ha validado contra Binance real** (sin acceso de red en el entorno de desarrollo); solo fixtures sintéticos deterministas.
- El recolector es solo REST: los datos de book/mark/depth son instantáneas con desfase entre llamadas (el bulk se pide al final para minimizarlo). La integración con WS en vivo queda pendiente; hoy solo se consume `FeedStatus`.
- Prefiltro top-80 por volumen 24h: sesgo hacia contratos grandes; los elegibles fuera del top-N no se evalúan ni se listan.
- Profundidad con 100 niveles: en contratos muy líquidos puede ser cota inferior (`depth_truncated`).
- Unidades de OI asumidas (base); pesos, umbrales, mapa de régimen y supuestos de coste no calibrados.
- Régimen en un único intervalo (15m); sin multi-timeframe.
- Un ranking alto no implica oportunidad: no hay validación out-of-sample ni de rentabilidad.
- TradFi Perps: no elegible (stub).
