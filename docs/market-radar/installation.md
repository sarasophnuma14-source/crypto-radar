# MARKET RADAR FUTURES: instalación (Fase D)

Módulo aislado en `market_radar/`. No importa nada de `radar/` (Crypto Radar 2.1) ni usa su `requirements.txt`, `main.py` o `render.yaml`.

## Requisitos
- Python 3.12 (probado con 3.12.3).
- Dependencia propia: `market_radar/requirements.txt` → `websockets==17.4`. REST y tests usan la librería estándar.

## Instalación (entorno virtual fuera del repositorio recomendado)
```bash
python3 -m venv /tmp/mr-venv
/tmp/mr-venv/bin/pip install -r market_radar/requirements.txt
```

## Pruebas (sin Internet)
```bash
python3 -m unittest discover -s market_radar/tests -t .
```
Todas las pruebas usan fixtures en `market_radar/tests/fixtures/` y transportes/WebSockets simulados.
Los tests de `ws_client` requieren `websockets` solo si se usa la conexión real; con el `connect` simulado no se importa.

## Configuración
| Variable | Valor | Efecto |
|---|---|---|
| `BINANCE_LIVE_ENABLED` | sin definir o `false` | Único valor válido. Cualquier otro (`true`, `1`, vacío…) lanza `LiveTradingForbidden`. |
| `MARKET_RADAR_REST_BASE_URL` | `https://fapi.binance.com` | Solo hosts de la lista blanca (`fapi.binance.com`). |
| `MARKET_RADAR_WS_BASE_URL` | `wss://fstream.binance.com` | Solo `fstream.binance.com`. |
| `MARKET_RADAR_HTTP_TIMEOUT` | `10` | Segundos. |
| `MARKET_RADAR_WEIGHT_BUDGET` | `0.6` | Fracción del límite de peso/min (2400) que se permite usar. |
| `MARKET_RADAR_STALE_SECONDS` | `30` | Sin mensajes en este tiempo → conexión obsoleta → reconexión. |
| `MARKET_RADAR_LOG_LEVEL` | `INFO` | Logs JSON con redacción de credenciales. |

No se pide ni se lee ninguna API key. No hay variables para claves.

## Uso mínimo (solo lectura)
```python
from market_radar.config import load_settings
from market_radar.connectors.binance import BinanceUSDMPublicClient

client = BinanceUSDMPublicClient(load_settings())
info = client.exchange_info()
eligible = [i for i in info.instruments if i.eligible]
```
Nota: Binance puede responder HTTP 451 según jurisdicción/IP; el cliente lo reporta como `GeoRestrictedError` y no lo rodea.
El entorno de desarrollo de esta fase no tenía acceso a `fapi.binance.com`, así que **no se ha probado contra Binance real**.

## EMA20 Retest
```bash
python -m unittest discover -s market_radar/tests -t .          # pruebas de market_radar (sin red)
python tests/test_suite.py                                        # pruebas existentes de Crypto Radar
python -m market_radar.backtesting.run_ema20 --synthetic 6 --bars 20000   # datos SINTÉTICOS (no demuestra ventaja)
python -m market_radar.backtesting.run_ema20 --csv BTCUSDT=btc.csv        # con velas históricas reales
python -m market_radar.runtime.run_bot --check                    # estado de la barrera (sin red)
export BINANCE_TESTNET_API_KEY=...; export BINANCE_TESTNET_API_SECRET=...   # solo Testnet, sin permiso de retiro
python -m market_radar.runtime.run_bot --testnet
```
No definir `BINANCE_LIVE_ENABLED` (o dejarla en `false`). Requiere `websockets` (`market_radar/requirements.txt`) para el modo en vivo.
