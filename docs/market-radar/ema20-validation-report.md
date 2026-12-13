# EMA20 Retest — Informe de validación y auditoría

Rama `feature/market-radar-futures`. `BINANCE_LIVE_ENABLED` permanece `false` (valor por defecto; ausente ⇒ bloqueado).
Entorno de esta validación: **sin red y sin credenciales** (Binance producción y Testnet inalcanzables).

## 1. Vulnerabilidades (auditoría de seguridad)

| # | Hallazgo | Estado |
|---|----------|--------|
| 1 | Diferencial de parser de URL: `https://fapi.binance.com\@testnet.binancefuture.com` pasaba la barrera | CORREGIDO (`guard._assert_testnet_url`: rechaza `\ @ # ?`, espacios, no-ASCII, puerto ≠ 443, ruta ≠ `/`) |
| 2 | Un secreto "pelado" en el mensaje de error del exchange no se redactaba | CORREGIDO (`adapter._scrub` en excepciones y logs; `from None`) |
| 3 | Artefactos locales (`*.sqlite3`, `.env*`, `bt_data/`, `bt_out/`) no ignorados | CORREGIDO (`.gitignore`; `data/` → `/data/` solo afecta a la raíz) |
| 4 | `RiskState.day_start_ms=0` desactivaba la pérdida diaria en el día 0 | CORREGIDO (centinela -1) |
| 5 | Una respuesta `FILLED` de la orden se daba por posición abierta sin consultar el estado | CORREGIDO (`_position_confirmed`; si no se ve la posición ⇒ `FILL_UNVERIFIED`, registro en `ENTRY_SENT` para el Reconciler) |

Pruebas negativas de elusión: `tests/test_security_bypass.py` (21), `test_prod_lock_source.py`, `test_security.py`.
Cambios en `test_security.py`: el escaneo de solo lectura excluye `execution/` y `sim_exchange.py` (por diseño firman) y permite
`hashlib` **solo** en `backtesting/protocol.py` (SHA-256 del bloqueo OOS). Ninguna protección fue debilitada.
No hay secretos en el árbol ni en el diff (escaneo de patrones, ver comandos).

## 2. Testnet — INFORME: NO EJECUTADA

Batería: `python -m market_radar.integration.testnet_battery` (requiere `BINANCE_TESTNET_API_KEY/SECRET`). Resultado en este entorno:

| Prueba | Estado |
|---|---|
| 1 Conexión autenticada | NO EJECUTADA |
| 2 Balance | NO EJECUTADA |
| 3 Instrumentos | NO EJECUTADA |
| 4 Posiciones | NO EJECUTADA |
| 5 Apertura de posición de prueba | NO EJECUTADA |
| 6 Stop loss (algoOrder) | NO EJECUTADA |
| 7 Take profit (algoOrder) | NO EJECUTADA |
| 8 Órdenes activas | NO EJECUTADA |
| 9 Cancelación | NO EJECUTADA |
| 10 Reconciliación tras reinicio | NO EJECUTADA |

La batería solo marca PASSED tras comprobar el estado real devuelto por el exchange; sin credenciales/red todo queda
NOT_EXECUTED (exit 4); un rechazo es FAILED (exit 1). Limpia siempre la posición y las órdenes de prueba. La lógica se probó
contra el simulador (`tests/test_testnet_battery.py`), lo cual NO sustituye a Testnet.

Endpoint Algo (verificado solo con la documentación oficial, no en vivo): `POST/DELETE/GET /fapi/v1/algoOrder`,
`algoType=CONDITIONAL`, tipos STOP_MARKET/TAKE_PROFIT_MARKET, `triggerPrice`, `clientAlgoId`, respuesta `algoId/algoStatus`;
con `closePosition=true` no se admiten `quantity`/`reduceOnly` (el adaptador usa `quantity`+`reduceOnly`). Debe confirmarse en Testnet.

## 3. Riesgo
`tests/test_risk_math.py` (17): casos numéricos a mano, verificación independiente con `Fraction`, barridos aleatorios de
1500/500 casos: pérdida ≤ 1 % incluyendo comisiones y slippage, redondeo a step/tick, SL estructural, TP 2R, exposición,
pérdida diaria, posiciones simultáneas, pausa tras 3 pérdidas.

## 4. Backtest real — PREPARADO, NO EJECUTADO con datos reales
`python -m market_radar.backtesting.run_real_backtest --fetch --data-dir bt_data --config cfg.json --out bt_out`
Incluye comisiones, slippage (global o medido por símbolo), funding, universo punto-en-el-tiempo, delisting (cierre `DELISTED`),
filtro de liquidez con datos pasados, walk-forward, PF/expectancy/drawdown/por símbolo/por dirección.
Protocolo: parámetros congelados por hash; OOS oculto salvo `--final-oos`, que escribe `oos_lock.json` y **falla (exit 5)** si
la configuración cambió tras haber revelado el OOS. Sin datos: exit 4, no se fabrica nada. Veredictos posibles: INCONCLUSIVE /
NEGATIVE_EXPECTANCY / NO_EVIDENCE_OF_EDGE / POSITIVE_EVIDENCE_NOT_PROOF (nunca "probado").
No hay resultado real; las corridas sintéticas (PF≈0.65–0.77) no dicen nada sobre ventaja real.

## 5. Resiliencia (prueba → test)
- Desconexiones/reconexión WS: `test_runtime.test_websocket_reconnect_resyncs_and_no_duplicate_orders`
- Reinicios / señal duplicada: `test_fresh_engine_after_restart…`, `test_duplicate_signal_does_not_duplicate_orders`
- Datos duplicados/atrasados: `test_signal_emitted_once_and_duplicates_ignored`, `test_stale_detection`
- Actualización del universo: `test_runtime.test_universe_update_between_refreshes`
- Recuperación de posiciones: `test_restart_with_open_position_no_duplicates`, `…restores_missing_protection`, `…orphan…`
- Pérdida de conexión durante una orden: `test_timeout_after_execution_resolved_without_resend`, `…without_execution_not_blindly_resent`
- Fallo al colocar el stop: `test_failed_stop_triggers_emergency_close`, `test_failed_stop_and_failed_close_halts_system`
- Nunca asumir ejecución: `test_filled_response_without_real_position_is_not_assumed_open`

## 6. Pendientes
Ejecutar la batería en Testnet; confirmar el endpoint Algo en vivo; descargar históricos reales y fijar el protocolo antes de
mirar el OOS; medir comisiones/slippage reales (hoy 5 bps/2 bps asumidos); sesgo de supervivencia (`exchangeInfo` solo lista
contratos vigentes); modo one-way únicamente; sin user-data stream (reconciliación por sondeo); funding aproximado con la
apertura de la vela; las órdenes algo disparadas generan `actualOrderId` que el reconciler podría no mapear.

## Comandos
```
python -m unittest discover -s market_radar/tests -t .
python tests/test_suite.py
python -m market_radar.integration.testnet_battery      # exit 4 sin credenciales
python -m market_radar.runtime.run_bot --check
```

---

## Auditoría correctiva (commit auditado `f74aaff`)

Cada hallazgo se corrige con pruebas que lo reproducen. Testnet y el backtest real siguen **NO EJECUTADOS** (sin red ni credenciales); el OOS no se ha ejecutado ni revelado.

| Hallazgo | Corrección | Pruebas |
|---|---|---|
| P0-1 Resultado ambiguo | `OrderOutcomeUnknown` sin resolver → `PENDING/ENTRY_OUTCOME_UNKNOWN`, señal `ENTRY_UNRESOLVED` (reserva de `signal_id` y exposición), símbolo bloqueado, alerta persistente. `resolve_unresolved()` reconcilia por `clientOrderId`, órdenes, posiciones y fills; nunca reenvía; cancela idempotentemente; `mark_resolved_manually` auditado. Se ejecuta en `sync_closed` y al reiniciar (`Reconciler`). | `test_execution_audit.py` (timeout con/sin ejecución, exchange inconsistente, reinicio, orden hallada tras varias consultas) |
| P0-2 Riesgo post-fill | `_verify_fill_risk`: recalcula con fill real, stop, comisiones y slippage; eventos `RISK_RECALCULATED`/`RISK_REDUCED`; reduce con orden reduce-only o cierra (`RISK_EXCEEDED_AFTER_FILL`); el stop nunca se ensancha. | `test_execution_audit.py` (slippage > 2 bps, fills parciales, referencia vs ejecutado) |
| P0-3 Candado OOS | `oos_lock.json` guarda y hashea: config cruda y efectiva, SHA-256 de cada archivo (velas, funding, `meta.json`), fechas efectivas, universo, selección, supuestos de coste. Con candado existente, cualquier ejecución que difiera → exit 5, sin resultados; `--fetch` rechazado; re-verificación tras la ejecución; `--pin-lock`. | `OosDataLockTests` (sustitución de CSV, funding, meta, archivo añadido, config/costes, candado manipulado, pin) |
| P1-4 Costes | `meta.costs` por componente: comisión, slippage entrada/salida, funding; cada uno `ASSUMED`/`MEASURED`/`OBSERVED_HISTORICAL`/`NOT_INCLUDED` con fuente y total aplicado. `cost_basis` en la config exige fuente. | `CostTransparencyTests` |
| P1-5 Pérdida diaria | Pérdida realizada + PnL no realizado negativo; si el no realizado no está disponible → `UNREALIZED_PNL_UNAVAILABLE` (bloquea); exposición = máx(interna, exchange); estado de riesgo persistido y restaurado. | `test_execution_audit.py` |

Limitación: borrar `oos_lock.json` elude el candado; fijar el hash externamente con `--pin-lock`.

---

## Tercera auditoría correctiva (commit base `9b34bd5`)

Testnet y el backtest real siguen **NO EJECUTADOS**; OOS no ejecutado ni revelado; LIVE bloqueado.

| Hallazgo | Corrección | Pruebas (fallan con el código anterior) |
|---|---|---|
| P0-6 Adopción de posiciones | Eliminada la rama `ENTRY_ADOPTED_FROM_POSITION`. Solo se recupera con orden o fills que lleven el `clientOrderId` de la señal; se protege como máximo la cantidad evidenciada. Una posición sin esa evidencia → `ORPHAN_POSITION_DETECTED`, alerta `orphan:{símbolo}`, señal en `ENTRY_UNRESOLVED`, símbolo bloqueado, sin SL/TP; el periodo de gracia no la libera. Resolución manual (`mark_resolved_manually`) auditada. | `AmbiguousEntryTests`: posición manual LONG, otro sistema con menor cantidad, dirección contraria, recuperación con clientOrderId, reinicio, sin segunda entrada |
| P0-7 PnL no realizado | `unrealized_loss_total` suma `min(pnl_i, 0)` por posición; `check_entry` acepta la lista. `None`/NaN/inf/no numérico → `UNREALIZED_PNL_UNAVAILABLE`. El umbral exacto bloquea (`<=`). `OrderManager` pasa un PnL por posición. | `UnrealizedPerPositionTests` (-500/+400 → -500; -500/-400 → -900; +500/+400 → 0; -200 y -150 → -350; inválidos; umbral exacto; integración con exchange simulado) y reinicio (`test_restart_restores_pause_halt_and_daily_loss`) |
| P1-8 Cobertura de funding | `funding_coverage`: exige cada liquidación (00/08/16 UTC, ±5 min) que cruza cada operación. `OBSERVED_HISTORICAL` solo con cobertura completa; `MIXED` parcial; `NOT_INCLUDED` sin datos aplicables. Informa símbolos y liquidaciones sin cobertura y símbolos sin operaciones. Se mantiene la aproximación del mark price con la apertura de vela. | `FundingCoverageTests` |

Nota: `test_position_without_order_or_fills_is_adopted_and_protected` codificaba el comportamiento inseguro y se sustituyó por las pruebas negativas anteriores (cambio de requisito, no ocultación de un fallo).

---

## Cuarta ronda: auditoría final de reconciliación (base `958060b`)

Testnet, backtest real y OOS **NO EJECUTADOS**. LIVE bloqueado. El bot no se declara rentable ni apto para producción.

### P1-9 Funding sin liquidaciones aplicables
`funding_coverage` clasifica: `OBSERVED_HISTORICAL` (todas las liquidaciones aplicables cubiertas), `MIXED` (parcial), `NOT_INCLUDED` (aplicables sin datos), **`NOT_APPLICABLE`** (ninguna operación cruza una liquidación; existir registros no cuenta como aplicado). El resumen de costes tiene `not_applicable_components`, que no se cuenta ni como observado ni como supuesto. No cambia PnL ni métricas. Se mantiene la aproximación del mark price con la apertura de la vela y la lista de liquidaciones sin cobertura. Pruebas: `FundingCoverageTests`, `CostTransparencyTests`. Dos pruebas previas (`test_slippage_measured_does_not_label_commission_measured`, `..._report_keeps_approximation_note`) esperaban la etiqueta antigua en el caso sin liquidaciones; se actualizaron por el cambio de requisito.

### Hallazgos de la auditoría de reconciliación
| # | Sev. | Hallazgo (reproducido con prueba que falla sin la corrección) | Corrección | Estado |
|---|---|---|---|---|
| R1 | P0 | Un SL se daba por colocado solo con la respuesta de envío | `_place_cond` consulta el estado real (`NEW`); si no es visible → `PROTECTIVE_UNVERIFIED`, reintento y, si falla, cierre de emergencia | Corregido y verificado (simulador) |
| R2 | P0 | El cierre de emergencia se daba por hecho al enviar; no se comprobaba la posición | `_position_gone` confirma que no queda posición; si no (o no se puede consultar) → `EMERGENCY_CLOSE_FAILED`, `manual_halt` persistido y alerta `halt:{símbolo}` | Corregido y verificado (simulador) |
| R3 | P0 | Tras reinicio, `ENTRY_SENT` sin orden visible se marcaba `FAILED` (suponía no ejecutada) y una ejecutada con restos vivos no cancelaba el resto | `ENTRY_SENT` → `ENTRY_UNRESOLVED` (reserva + alerta) y resolución por evidencia de `clientOrderId`; cancela el remanente; solo `CLAIMED` (nunca enviada) se descarta | Corregido y verificado (simulador) |
| R4 | P0 | El reconciliador protegía una posición aunque su dirección contradijera la señal | `RECONCILE_POSITION_CONTRADICTION`: huérfana, alerta, sin SL/TP | Corregido y verificado |
| R5 | P1 | Cantidad mayor a la abierta por el bot se protegía entera | Se protege solo la cantidad propia y se alerta `excess:{símbolo}` | Corregido y verificado |
| R6 | P1 | Un fallo al leer posiciones/órdenes rompía la reconciliación sin bloquear | `RECONCILE_INCOMPLETE`: entradas bloqueadas (`STATE_NOT_VERIFIED`) y alerta hasta verificar | Corregido y verificado |
| R7 | P1 | SL/TP ya disparados con la posición aún abierta podían duplicarse | Se consulta el estado Algo antes de recolocar; `TRIGGERING/TRIGGERED/FINISHED` → no se duplica, alerta `triggered:{sid}` | Corregido (simulador); pendiente de validación externa |
| R8 | P1 | Relación `clientAlgoId`/`algoId`/`actualOrderId` no demostrada | Ver limitación; `ALGO_RECONCILIATION_VALIDATED=False` bloquea `run_bot --testnet` (exit 6) | **PENDIENTE DE VALIDACIÓN EXTERNA** |

### Limitación Algo (no demostrada)
Un `clientAlgoId` activo se consulta por `GET /fapi/v1/algoOrder` y `openAlgoOrders`; al dispararse Binance crea una orden normal (`actualOrderId`) cuyo `clientOrderId` **no está demostrado** que coincida con el `clientAlgoId`. Por eso el reconciliador no atribuye fills por id de las órdenes disparadas: `finalize` usa los fills del símbolo desde la apertura (válido en modo one-way con una posición por símbolo) y el motivo de salida depende de `algoStatus`; si no puede leerse queda `UNKNOWN_EXIT`. Los nombres de estados `algoStatus` provienen de la documentación y no se han probado contra Testnet. El simulador es optimista (los disparos conservan el id). Mientras no se valide con la batería de Testnet, el modo operativo Testnet permanece bloqueado.

### Protecciones anteriores
Siguen vigentes y probadas: P0-1 (`test_execution_audit`), P0-2, P0-3 (`OosDataLockTests`), P1-4, P1-5, P0-6, P0-7, P1-8. Ninguna se relajó.

### CI
`.github/workflows/market-radar-ci.yml` (solo `feature/market-radar-futures` y `workflow_dispatch`, permisos de solo lectura, sin secretos): jobs `tests`, `security` (run_bot --check, bypass, escaneo de secretos `.github/scripts/secret_scan.py`) e `integrity` (compilación, pyflakes, ausencia de lock/db/.env versionados, LIVE nunca `true`).

---

## Quinta ronda: R8, modelo de identificadores Algo (base `aad3532`)

**R8 NO está resuelto. `ALGO_RECONCILIATION_VALIDATED` permanece en `False`; Testnet operativo sigue bloqueado.** Testnet, backtest real y OOS: NO EJECUTADOS. LIVE bloqueado.

### Procedencia (limitación crítica)
La documentación oficial de Binance **no pudo consultarse** desde este entorno (sin resolución DNS / acceso denegado). Los JSON de `test_algo_reconciliation.py` reproducen la forma que el adaptador espera, de memoria; **no son ejemplos oficiales ni capturas de Testnet**. El simulador tampoco es evidencia de compatibilidad.

### Modelo implementado (hipótesis a validar)
| Dato | Endpoint (hipótesis) | Campo | Uso en el código |
|---|---|---|---|
| clientAlgoId | POST/GET/DELETE `/fapi/v1/algoOrder` (parámetro `clientAlgoId`) | `clientAlgoId` | id determinista del bot; clave de consulta/cancelación Algo |
| algoId | respuestas Algo | `algoId` | `OrderInfo.order_id` (solo con `is_algo`); nunca se usa como orderId |
| actualOrderId | consulta Algo tras el disparo | `actualOrderId` | `OrderInfo.actual_order_id`; se consulta la orden NORMAL por `orderId` (`GET /fapi/v1/order`) |
| clientOrderId de la orden resultante | orden normal | `clientOrderId` | NO se asume igual al clientAlgoId |
| fills | `GET /fapi/v1/userTrades?orderId=` | `orderId` | `Fill.order_id`; atribución de salida por orderId |

### Comportamiento
`OrderManager.algo_resolution` devuelve LIVE / ABSENT / FIRED_EXECUTED / FIRED_PENDING / FIRED_FAILED / UNPROVEN / ERROR. Un `algoStatus` ausente o no documentado ya no equivale a NEW (antes sí). Una orden disparada solo se da por ejecutada si la orden normal (por `actualOrderId`) existe, es del símbolo y está FILLED. UNPROVEN bloquea entradas (`STATE_NOT_VERIFIED`) con alerta persistente; disparada con posición abierta no duplica SL/TP ni se declara protegida; stop disparado cuya orden normal falló → cierre de emergencia confirmado. `finalize` guarda `exit_evidence` (`ORDER_ID_VERIFIED` / `UNVERIFIED`). Pruebas: `test_algo_reconciliation.py` (20).

### Condiciones para autorizar la validación Testnet
1. Autorización expresa del titular y credenciales Testnet propias (nunca producción), con `BINANCE_LIVE_ENABLED` ausente.
2. Contrastar este modelo con la documentación oficial vigente y corregir las hipótesis de la tabla.
3. Capturar respuestas reales (crear, consultar, abiertas, cancelar, orden resultante del disparo, userTrades) sin claves, y sustituir los fixtures por ellas.
4. Confirmar en Testnet que `actualOrderId` se rellena al disparo y qué `clientOrderId` tiene la orden resultante.
5. Solo entonces, y con revisión independiente, cambiar la bandera.


---

## Sexta ronda: contrato REST Algo contrastado con documentación oficial (13-12-2026)

**Alcance:** revisión documental y corrección estática de parámetros. No se ejecutaron peticiones firmadas, órdenes ni pruebas contra Testnet.

Fuente oficial consultada: Binance Developer Documentation, USDⓈ-M Futures REST API — Trade:
https://developers.binance.com/en/docs/derivatives/usds-margined-futures/trade/rest-api

### Contrato confirmado

| Operación | Endpoint | Parámetros relevantes confirmados |
|---|---|---|
| Crear condicional | POST `/fapi/v1/algoOrder` | `algoType=CONDITIONAL`, `symbol`, `side`, `type`, `triggerPrice`, `quantity`, `reduceOnly`, `clientAlgoId` según el tipo de orden |
| Consultar Algo | GET `/fapi/v1/algoOrder` | `algoId` o `clientAlgoId`; no requiere `symbol` |
| Cancelar Algo | DELETE `/fapi/v1/algoOrder` | `algoId` o `clientAlgoId`; no requiere `symbol` |
| Listar Algo abiertas | GET `/fapi/v1/openAlgoOrders` | `symbol` es opcional |
| Consultar orden normal disparada | GET `/fapi/v1/order` | `symbol` y `orderId` o `origClientOrderId` |
| Consultar fills | GET `/fapi/v1/userTrades` | `symbol`; `orderId` puede filtrar los fills de la orden resultante |

La documentación confirma que `actualOrderId` es una cadena vacía mientras la Algo no se dispara y contiene el `orderId` de la orden normal al dispararse. El identificador de cliente de esa orden normal no debe confundirse con `clientAlgoId`.

### Corrección aplicada en esta ronda

- `get_order(..., algo=True)` ya no envía `symbol` a `GET /fapi/v1/algoOrder`; consulta por `clientAlgoId`.
- `cancel_order(..., algo=True)` ya no envía `symbol` a `DELETE /fapi/v1/algoOrder`; cancela por `clientAlgoId`.
- Las rutas de órdenes normales conservan `symbol`, porque el contrato de `GET/DELETE /fapi/v1/order` sí lo requiere.
- Las pruebas R8 verifican que las solicitudes GET/DELETE Algo no incluyen `symbol`.
- Los fixtures siguen siendo sintéticos: su estructura se basa en el esquema documentado, pero no son capturas de Binance ni evidencia Testnet.

### Dictamen R8 actualizado

**CERRADA EN REVISIÓN DOCUMENTAL Y CONTRATO ESTÁTICO; NO VALIDADA OPERACIONALMENTE.**

La separación `clientAlgoId` / `algoId` / `actualOrderId`, la consulta de la orden normal por `actualOrderId` y la atribución de fills por `orderId` son coherentes con el contrato REST documentado. Se corrigió el parámetro extra `symbol` en consulta y cancelación Algo.

No se afirma que la integración real funcione: no hay capturas Testnet, no se verificaron respuestas en vivo ni se ejecutó la batería. `ALGO_RECONCILIATION_VALIDATED` permanece **False** y `run_bot --testnet` operativo sigue bloqueado. LIVE, backtest real y OOS continúan sin ejecutar.
