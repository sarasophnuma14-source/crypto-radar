# EMA20 Retest — seguridad y bloqueo de producción

## Estado
**Producción BLOQUEADA de forma permanente en este código.** No existe interruptor de configuración que habilite órdenes reales.

## Barrera central (`market_radar/execution/guard.py::assert_order_allowed`)
- Entorno `LIVE`: rechazado siempre (`LiveTradingForbidden`).
- `BINANCE_LIVE_ENABLED`: ausente = bloqueado; cualquier valor distinto de `false` aborta (también con Testnet/Paper).
- `TESTNET` solo con `https://testnet.binancefuture.com`; hosts de producción (`fapi*.binance.com`, …) rechazados.
- Se invoca en: constructor del adaptador, **cada** petición firmada (`_signed`), `OrderManager.submit`, y `SimExchange`.
- El adaptador tiene lista cerrada `(método, ruta)`: sin retiros, transferencias, listenKey, leverage ni gestión de claves.

## Credenciales
| Variable | Uso |
|---|---|
| `BINANCE_LIVE_ENABLED` | Debe estar ausente o `false`. Nunca ponerla a otro valor. |
| `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` | Solo Testnet. Sin ellas no se envían órdenes. |

Las variables de producción no se leen en ningún punto. Las claves no se imprimen (`repr` enmascarado, logs redactados) ni se
guardan en el repositorio ni en la base de auditoría. Crear las claves de Testnet **sin permiso de retiro**.

## Procedimiento de liberación (independiente, NO implementado)
Habilitar producción exigiría, como mínimo y en una revisión aparte: (1) resultado OOS con evidencia estadística suficiente y
semanas de Testnet/paper sin incidencias; (2) un cambio de código revisado del guard y su suite de pruebas; (3) claves nuevas sin
retiro y con restricción de IP; (4) autorización explícita del propietario. Ningún script ni variable de entorno sustituye esto.

## Pruebas que lo verifican
`market_radar/tests/test_execution.py` (barrera, adaptador, credenciales), `test_prod_lock_source.py` (auditoría estática),
`test_security.py` (config). Comando: `python -m unittest discover -s market_radar/tests -t .`

## Riesgos conocidos
- Los endpoints Algo (SL/TP) no están verificados contra la Testnet real; el adaptador solo se probó con transporte simulado.
- Modo de posición one-way únicamente. Sin stream de usuario: reconciliación por sondeo.
- Comisión (5 bps) y slippage (2 bps) por lado son supuestos, no medidos.
- Un stop-market puede ejecutarse con deslizamiento mayor al estimado; el 1 % es riesgo estimado, no garantizado.
