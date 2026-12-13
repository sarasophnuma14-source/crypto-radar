# MARKET RADAR FUTURES: arquitectura (estado Fase E1)

Monolito modular en Python, aislado en `market_radar/`. Sin microservicios.

```
                 ┌──────────────── market_radar/ (Fase D implementada: marcado ■) ────────────────┐
 Binance USDⓈ-M │ ■ connectors/binance/                                                          │
 REST público ──┼─►  rest.py ── ratelimit.py ── parsers.py ──┐                                    │
 WS público   ──┼─►  ws_client.py ── streams.py ── orderbook.py ─┤► ■ domain/models.py (tipos)    │
                │     tradfi.py (stub)                          │                                │
                │ ■ data/ validation.py, instruments.py ◄───────┘                                │
                │ ■ config.py (BINANCE_LIVE_ENABLED=false) · ■ logging_utils.py (JSON+redacción)  │
                │ ■ scanner/ (E1, ver scanner.md) · ■ quant/indicators.py (EMA, ATR, ADX)          │
                │ □ strategies/ risk/ portfolio/ execution/ paper/ backtesting/  │
                │   analytics/ api/ dashboard/   → reservados, vacíos (fases posteriores)          │
                └────────────────────────────────────────────────────────────────────────────────┘
 radar/ (Crypto Radar 2.1) — no se importa ni se modifica.
```

## Contratos internos (Fase D)
- `domain.models`: dataclasses inmutables (`Instrument`, `Candle`, `OrderBookSnapshot`, `BookTicker`, `MarkPrice`, `FundingRatePoint`, `OpenInterest`, `AggTrade`, `Ticker24h`, `ExchangeInfo`). Tick/step/notional en `Decimal`; precios y cantidades de mercado en `float`.
- `Instrument.eligible`: perpetuo (`CRYPTO_PERP`), `status == TRADING` y reglas (tick, step, minQty, minNotional) conocidas. Contratos de entrega, tipos desconocidos y TradFi quedan **no elegibles**.
- `Candle.closed`: las señales solo deben usar velas cerradas (`data.validation.closed_only`).
- `StreamReset`: evento sintético tras toda reconexión; los consumidores deben reiniciar libros y secuencias.
- `MarketStream.entries_allowed`: `False` si no hay conexión fresca. Será una condición de veto para Risk Guardian (fase F).

## Decisiones de diseño
1. **Lista cerrada de endpoints** (`ALLOWED_PATHS`) y solo `GET`; sin firma ni cabeceras de autenticación. No existe código de órdenes, cuenta, listenKey, transferencias ni retiros.
2. **Fallo cerrado**: `BINANCE_LIVE_ENABLED` distinto de `false` aborta; hosts fuera de lista blanca abortan; los conectores re-verifican la variable al construirse.
3. **Rate limit**: ventana deslizante de 1 min con presupuesto (60 % por defecto), sincronizada con `X-MBX-USED-WEIGHT-1M`; 429 → enfriamiento sin reintento; 418 → bloqueo local.
4. **WebSocket**: reconexión con backoff exponencial + jitter, reconexión planificada a las 23 h, detección de silencio, cola acotada (desbordamiento ⇒ reconexión, nunca descarte silencioso), duplicados/huecos de `aggTrade` detectados, errores de handler aislados.
5. **Libro local**: algoritmo oficial (U ≤ lastUpdateId ≤ u, `pu == u` previo, qty 0 elimina, libro cruzado ⇒ desincronización). El libro desincronizado no acepta eventos hasta un nuevo snapshot.
6. **Registro de instrumentos**: `InstrumentRegistry.update()` devuelve `ADDED/REMOVED/RULES_CHANGED` para reconciliar cambios de reglas del contrato.

## Pendiente (no implementado)
Orquestador snapshot-REST + stream de libro (la pieza `LocalOrderBook` ya implementa las reglas), recuperación REST de huecos de `aggTrade`, persistencia, integración del scanner con el stream WS en vivo (E1 solo consume `FeedStatus`), estrategias, Risk Guardian, paper execution, backtesting, dashboard, COIN-M (pospuesto), TradFi Perps (stub).

## EMA20 Retest (fases B–I)
Ver `ema20-retest-spec.md` (estrategia) y `ema20-retest-security.md` (bloqueo de producción).

| Capa | Módulo |
|---|---|
| Market data | `connectors/binance`, `runtime/feed.py` (solo velas cerradas, resync REST), `runtime/universe.py` |
| Strategy engine | `strategies/ema20_retest.py` (máquina de estados causal) |
| Risk manager | `risk/manager.py` (`build_plan`, `RiskManager`) |
| Order manager | `execution/order_manager.py` (idempotencia por `clientOrderId`, SL/TP, cierre de emergencia) |
| Exchange adapter | `execution/adapter.py` (Testnet), `paper/sim_exchange.py` (PAPER) |
| Position reconciler | `execution/reconciler.py` |
| Audit logger | `persistence/store.py` (SQLite, eventos append-only) |
| Backtester | `backtesting/ema20_backtest.py`, CLI `backtesting/run_ema20.py` |
| Orquestación | `runtime/bot.py`, CLI `runtime/run_bot.py` (solo Testnet) |

Nota: la lista «Pendiente» anterior refleja la fase de solo lectura. Los conectores siguen siendo solo-lectura; las órdenes viven
únicamente en `execution/` detrás de la barrera.
