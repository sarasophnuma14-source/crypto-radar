# Radar probabilístico + niveles técnicos (réplica funcional)

## Objetivo
Incorporar las dos capacidades visibles en las grabaciones: (1) panel en vivo UP / DOWN / NEUTRAL con fuerza, indecisión y evolución del score; (2) gráfico OHLCV con soportes/resistencias, ruptura/retest, invalidación y objetivos estructurales. Se replica el comportamiento analítico, no la marca ni los activos visuales de terceros.

## Restricciones
- Rama aislada `feature/probability-levels-radar`, basada en `feature/market-radar-futures`.
- No modificar `main`, no hacer merge ni desplegar.
- Solo lectura de datos públicos Binance USDⓈ-M Futures; modo PAPER/diagnóstico.
- Órdenes reales deshabilitadas; no leer claves privadas.
- Usar velas cerradas. No inventar probabilidades ni llamar probabilidad estadística a un score no calibrado.

## A. Probability Engine
Entradas: velas cerradas 1m/5m/15m; spread y profundidad solo si están disponibles y validados.
Salidas: `up_score`, `down_score`, `neutral_score` (0–100, suma 100), dirección, confianza, drivers con peso/evidencia/timeframe, cierre de vela, timestamp, calidad y antigüedad de datos.

Familias de evidencia sin doble conteo:
1. Tendencia EMA20/50/200 y pendiente.
2. Momentum y estructura de máximos/mínimos.
3. ATR, compresión y expansión de volatilidad.
4. Volumen relativo.
5. Ruptura confirmada y retesteo.
6. Spread, profundidad y desequilibrio del libro (solo datos válidos).
7. Funding y open interest como contexto, nunca disparador único.

Cálculo determinista, acotado y auditable. Datos faltantes reducen cobertura/confianza; nunca se convierten silenciosamente en evidencia neutral.

## B. Levels & Structure Engine
Calcular soportes/resistencias mediante pivotes confirmados y agrupación por tolerancia ATR; máximos/mínimos de sesión y rango reciente; zona de ruptura/retest; invalidación; ATR y distancias porcentuales/R; objetivos estructurales no garantizados. Cada nivel incluye precio, tipo, timeframe, fuerza/evidencias, toques, edad y estado. Sin repaint: un pivote solo se publica después de confirmarse con velas posteriores cerradas.

## C. Panel
Selector de símbolo y temporalidad (1m, 3m, 5m, 15m, 1h, 4h); velas/volumen/EMA20-50-200; líneas para soporte, resistencia, entrada de referencia, invalidación y objetivos; etiquetas de precio/distancia; panel lateral UP/DOWN/NEUTRAL con barras, fuerza, indecisión, drivers y cierre de última vela. Estados de conexión, datos retrasados, cobertura insuficiente y error. WebSocket con fallback REST y reconexión controlada.

## D. API
- `GET /api/market-radar/probability?symbol=BTCUSDT&interval=15m`
- `GET /api/market-radar/levels?symbol=BTCUSDT&interval=15m`
- `GET /api/market-radar/candles?symbol=BTCUSDT&interval=15m&limit=300`
- `GET /api/market-radar/snapshot?symbol=BTCUSDT&interval=15m`

Cada respuesta incluye fuente, timestamp, cierre de vela, calidad y antigüedad. Guardar snapshots útiles para auditoría, no ticks indiscriminadamente.

## E. Validación estadística
Los valores son inicialmente **scores relativos**, no probabilidades de ganar. Para llamarlos probabilidades: definir horizonte/evento objetivo; registrar predicciones fuera de muestra antes del resultado; medir Brier score, log loss, calibración por bins, cobertura y rendimiento por régimen; comparar baseline; separar calibración/test temporal; incluir costes, spread y slippage. Hasta superar esto, mostrar: "Score direccional experimental — no es probabilidad de rentabilidad".

## Criterios de aceptación
1. Actualización solo al cierre de vela; sin repaint.
2. UP + DOWN + NEUTRAL = 100.
3. Datos obsoletos/incompletos no producen señal accionable.
4. Niveles reproducibles sobre el mismo OHLCV.
5. Todo nivel identifica timeframe y evidencia.
6. Tests para tendencia alcista/bajista/lateral, gaps, volumen ausente, datos obsoletos y pivotes no confirmados.
7. Sin ejecución de órdenes ni ruta LIVE.
8. Walk-forward y calibración antes de promover scores a probabilidades.

## Secuencia
1. Auditar contratos y módulos existentes de `market_radar/`.
2. Implementar cálculo puro de scores/niveles.
3. Tests unitarios y fixtures OHLCV deterministas.
4. Endpoints aislados.
5. Panel y gráfico integrado en el frontend.
6. Replay/paper, walk-forward y calibración.
7. Seguridad/regresión; mantener sin merge ni deploy.

## Límites de la referencia
Las grabaciones permiten observar el panel de porcentajes UP/DOWN/NEUTRAL, etiquetas de fuerza/indecisión y un gráfico con niveles horizontales y zona de estructura. No revelan el algoritmo, pesos ni si los porcentajes están calibrados; esos elementos deben diseñarse y validarse en Crypto Radar, no asumirse como hechos.


## F. Signal lifecycle, timing and Telegram (tercera grabación)

La tercera grabación añade una consola de señal operativa y seguimiento de resultados. Incorporar estas capacidades como una capa separada del score direccional:

### Estados de señal
- `EXPERIMENTAL`: hipótesis generada, todavía no confirmada.
- `PENDING_CONFIRMATION`: espera el cierre/condición de confirmación definida.
- `CONFIRMED`: cumple reglas explícitas de confirmación.
- `ACTIVE`: señal confirmada cuyo horizonte sigue vigente.
- `TARGET_HIT`, `INVALIDATED`, `EXPIRED`: estados terminales.
No convertir una predicción experimental en señal confirmada por el mero paso del tiempo.

### Proyección temporal
Mostrar horizonte (p. ej. 15m), ventana temporal de observación y tiempo restante hasta el próximo cierre. Si se calcula un ETA de objetivo, etiquetarlo como estimación experimental y acompañarlo de rango/incertidumbre; nunca prometer un segundo exacto de llegada. No generar cuenta regresiva de entrada que incite a ejecutar sin confirmación.

### Dirección y consenso
Mostrar conteo de evidencias UP/DOWN/NEUTRAL y familia de origen. El conteo bruto no debe confundirse con probabilidad ni con votos independientes: indicadores correlacionados se agrupan por familia. Si la cobertura es baja o hay conflicto, mostrar SIN SEÑAL / NEUTRAL.

### Giro extremo y rebote
Detectar posible agotamiento/reversión usando extensión frente a ATR, cambio de momentum, volumen y recuperación/pérdida de nivel. Exigir confirmación con vela cerrada y registrar evidencia. Etiquetar como posible rebote hasta que se cumplan las condiciones.

### Registro, alertas y aprendizaje
- Mantener historial inmutable de cada predicción: instante de emisión, símbolo, marco temporal, dirección, score, drivers, precio de referencia, horizonte y versión del modelo.
- Registrar confirmación, invalidación, expiración y resultado final, incluyendo costes cuando aplique.
- Telegram: emitir eventos de nueva señal, confirmación, cambio de estado, objetivo, invalidación y resumen; deduplicar por ID/transición, respetar preferencias del usuario y limitar frecuencia.
- Evaluar cada versión del motor con Brier/log loss/calibración y resultados por régimen antes de modificar pesos. No autoajustar parámetros en producción sin experimento versionado y aprobación.

### Mercados de predicción externos
La pantalla filmada muestra también cotizaciones de un mercado de predicción (p. ej. contrato BTC 15 min). Tratar sus precios como fuente externa opcional y separada: mostrar fuente, hora, liquidez/spread y advertir que precio del contrato no equivale directamente a probabilidad calibrada. No conectar botones de compra/venta ni ejecutar operaciones. La primera versión debe limitarse a análisis y comparación informativa.

### Criterios adicionales
1. Cada señal tiene ID único y transiciones válidas; historial no se sobrescribe.
2. ETA y tiempo restante nunca se presentan como garantía.
3. Solo velas cerradas pueden confirmar señal.
4. Telegram deduplica y no emite alertas repetidas por cada refresco.
5. Toda predicción se registra antes de conocer su resultado.
6. La interfaz diferencia score, consenso, confirmación y resultado.
7. Integración de cotizaciones externas es opcional, de solo lectura y aislada del motor Binance.


## G. Restricción funcional no negociable: SOLO SEÑALES, CERO EJECUCIÓN

Crypto Radar es un sistema de análisis, generación, seguimiento y evaluación de señales. **No es un bot de trading y no debe enviar, crear, modificar ni cancelar órdenes.** Esta restricción prevalece sobre cualquier referencia visual de terceros y sobre cualquier configuración futura.

### Permitido
- Consumir datos públicos de mercado en modo lectura.
- Calcular y publicar señales LONG / SHORT / NEUTRAL (la dirección es informativa, no una orden).
- Mostrar precio de referencia, zona de entrada teórica, invalidación/stop técnico y objetivos teóricos, siempre etiquetados como niveles analíticos.
- Seguir la evolución de la señal y marcar confirmada, invalidada, objetivo alcanzado o expirada.
- Enviar alertas informativas por Telegram.
- Ejecutar backtests, replay y paper tracking internos sin conectividad de ejecución a un broker.

### Prohibido
- Enviar órdenes de mercado, límite, stop, take-profit u órdenes condicionadas a Binance, Kalshi o cualquier broker/exchange.
- Crear, editar, cancelar o cerrar órdenes o posiciones.
- Activar copy trading, auto-trading, ejecución delegada o endpoints de trading.
- Solicitar, almacenar o leer API keys, secretos o permisos de trading/retiro.
- Incluir botones de Comprar, Vender, Long, Short, Cerrar posición o cualquier control que ejecute una operación.
- Implementar un adaptador de ejecución, incluso si está etiquetado como PAPER/LIVE, o dejar una ruta LIVE latente.

### Arquitectura y controles obligatorios
1. El adaptador de mercado será estrictamente de solo lectura y usará únicamente endpoints públicos.
2. No habrá módulo de ejecución, broker u order manager ni cliente autenticado con permisos de trading.
3. Las rutas API solo expondrán datos, señales, historial, métricas y configuración de alertas; ninguna ruta aceptará instrucciones de órdenes.
4. Las referencias de entrada, stop e objetivos se nombrarán en UI y API como niveles analíticos/referenciales, nunca como órdenes.
5. Telegram solo enviará mensajes; no procesará comandos que abran, cierren o modifiquen operaciones.
6. Añadir tests estáticos y de integración que fallen si aparecen llamadas a endpoints de órdenes, métodos create/cancel order, credenciales privadas o controles de ejecución.
7. La configuración debe mantener ejecución deshabilitada por diseño, no solo mediante un flag configurable.
8. README, documentación, UI y mensajes de Telegram deben declarar claramente: “Sistema de señales. No ejecuta operaciones”.
9. No conectar mercados de predicción externos para comprar/vender contratos; cualquier dato externo futuro será solo lectura.
10. La aceptación de cada PR requiere demostrar que no existe camino técnico desde la interfaz, API, Telegram o backend hacia la ejecución de órdenes.

**Criterio de rechazo:** cualquier cambio que introduzca capacidad de enviar órdenes, aunque esté desactivada por defecto, se rechaza. El producto termina en la señal y su evaluación.
