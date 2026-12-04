# Conectores Binance (Fase D): solo lectura, USDⓈ-M Futures

## Fuentes oficiales consultadas
- Conector oficial `binance/binance-futures-connector-python` (`binance/um_futures/market.py`): lista de endpoints REST y enlaces a `developers.binance.com/docs/derivatives/usds-margined-futures/...`.
- Binance Developer Docs, *How to manage a local order book correctly* (USDⓈ-M Futures): reglas U/u/pu.
- Binance Developer Docs, *Important WebSocket Change Notice — Base URL Split & Migration* y anuncio del 2026-03-06: rutas `/public`, `/market`, `/private`; URLs legadas (`/ws`, `/stream`) retiradas el 2026-04-23.
- Binance Support: descripción de *TradFi Perps* (perpetuos USDⓈ-margined con horarios 24/5, sesiones y festivos).

Limitación: el entorno de desarrollo no podía resolver `developers.binance.com` ni `fapi.binance.com` directamente. La información viene del repositorio oficial del conector y de resultados de búsqueda de las páginas oficiales. **Ningún endpoint se probó contra Binance real.** Los pesos por endpoint son estimaciones para presupuestar; verifica contra la documentación vigente antes de la Fase E.

## REST (base `https://fapi.binance.com`, solo GET)
| Método del cliente | Endpoint | Peso estimado |
|---|---|---|
| `ping` | `/fapi/v1/ping` | 1 |
| `server_time_ms` | `/fapi/v1/time` | 1 |
| `exchange_info` (specs, estado, tick/step/minNotional, rateLimits) | `/fapi/v1/exchangeInfo` | 1 |
| `klines` (límite 1–1500) | `/fapi/v1/klines` | 1 / 2 / 5 / 10 según límite |
| `mark_price`, `mark_prices` (mark, index, funding actual) | `/fapi/v1/premiumIndex` | 1 (símbolo) / 10 (todos) |
| `funding_history`, `funding_info` | `/fapi/v1/fundingRate`, `/fapi/v1/fundingInfo` | 1 |
| `open_interest` | `/fapi/v1/openInterest` | 1 |
| `open_interest_hist` (solo últimos 30 días) | `/futures/data/openInterestHist` | 1 (presupuestado; documentado con límite propio) |
| `ticker_24h` | `/fapi/v1/ticker/24hr` | 1 / 40 |
| `book_ticker` | `/fapi/v1/ticker/bookTicker` | 2 / 5 |
| `depth` (5–1000) | `/fapi/v1/depth` | 2 / 5 / 10 / 20 |
| `agg_trades` | `/fapi/v1/aggTrades` | 20 |

Errores: 429 → `RateLimitError` (cooldown, sin reintento) · 418 → `IpBannedError` (bloqueo local) · 451 → `GeoRestrictedError` (sin rodeo) · 5xx/red → reintentos con backoff + jitter · otros 4xx → `BinanceAPIError(code, msg)` · JSON/campos inválidos → `DataValidationError`.

## WebSocket (base `wss://fstream.binance.com`)
Streams combinados `…/{route}/stream?streams=a/b`. Una conexión por ruta.
| Ruta | Streams permitidos |
|---|---|
| `/public` | `<s>@bookTicker`, `!bookTicker`, `<s>@depth[levels][@100ms|250ms|500ms]` |
| `/market` | `<s>@aggTrade`, `<s>@kline_<intervalo>`, `<s>@markPrice[@1s]`, `<s>@miniTicker`, `<s>@ticker`, arrays `!markPrice@arr`, `!miniTicker@arr`, `!ticker@arr` |
| `/private` | **No soportado** (`build_url` lo rechaza). |

Todo stream fuera de la lista blanca lanza `StreamError`. Máximo 200 streams por conexión por defecto (el límite de Binance es mayor; configurable hasta 1024).
El enrutado (qué stream va a `/public` o `/market`) se concentra en `streams.route_for`; si Binance lo cambia, es un único punto de ajuste.

## Cobertura por producto
| Capacidad | USDⓈ-M Crypto Perps | Contratos de entrega | TradFi Perps |
|---|---|---|---|
| Instrumentos/specs | Implementado | Parseado, no elegible | **Stub** (`tradfi.py`) |
| Velas, funding, OI, libro, trades | Implementado | No usado | Pendiente |
| Horarios/sesiones | N/A (24/7) | N/A | **No disponible**: pendiente de verificar fuente oficial; no se asume 24/7 |
| COIN-M | Pospuesto | | |

No se asume que TradFi Perps comparta todos los endpoints ni la forma de identificarlos en `exchangeInfo`. Hoy cualquier `contractType` desconocido se clasifica `UNKNOWN` y se excluye.

## Reconciliación y obsolescencia
- `InstrumentRegistry.update()` → cambios `ADDED/REMOVED/RULES_CHANGED`.
- `LocalOrderBook` → secuencia oficial, `OrderBookDesync` ante huecos/duplicados/libro cruzado.
- `MarketStream.health` → mensajes, latencia (E del evento vs reloj local: incluye desfase de reloj), reconexiones por causa, duplicados, huecos, errores de parseo, `entries_allowed`.
