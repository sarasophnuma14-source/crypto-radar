# Preregistro: señales v3

Escrito y guardado en git **antes** de calcular ningún resultado. Ninguna regla de este archivo se cambia después de ver datos. Si hace falta cambiar algo, se escribe una enmienda fechada abajo y se explica por qué.

## Por qué existe

El informe `research/edge/INFORME_VENTAJA.md` rechazó 23 configuraciones de tendencia y momentum diario solo largo. Las pruebas de EMA20 en 3m y 1h (PR #17) tampoco fueron rentables. Aquí se prueban familias distintas, con las mismas reglas de rigor.

## Datos

- Velas diarias spot de `data.binance.vision` (pares contra USDT), 2019-01 a 2026-11.
- Tasas de financiación de futuros perpetuos USDT-M de `data.binance.vision`, BTC y ETH, 2020-01 a 2026-11.
- Día = vela diaria de Binance (cierre 00:00 UTC).

## Periodos (fijos)

| Tramo | Desde | Hasta |
|---|---|---|
| Dev | 2020-01-01 | 2022-12-31 |
| Val | 2023-01-01 | 2024-06-30 |
| Holdout | 2024-07-01 | 2026-11-30 |

Aviso honesto: el holdout ya se miró en estudios anteriores de este repositorio con otras reglas. No está "virgen"; eso hace que un aprobado aquí valga algo menos.

Los indicadores pueden usar datos anteriores al inicio de cada tramo (calentamiento), nunca datos futuros.

## Ejecución y costos

- La señal se decide con el cierre del día t y se ejecuta al precio de apertura del día t+1.
- Costo por lado (comisión + deslizamiento): 0,12 % en BTC y ETH, 0,25 % en las demás monedas.
- Prueba de estrés: los mismos resultados con costos ×2.
- Sin apalancamiento, sin cortos. El efectivo rinde 0 %.

## Familias de hipótesis (13 configuraciones)

**H1. Tendencia BTC/ETH.** Cartera 50/50 entre BTC y ETH, cada mitad se maneja sola: se tiene el activo si el cierre > SMA N, si no, efectivo. N ∈ {50, 100, 200}. Referencia: comprar y mantener 50/50 BTC/ETH con rebalanceo diario sin costo.

**H2. Reversión de corto plazo en BTC/ETH.** Para cada activo: si el retorno del día < −2σ (σ = desviación estándar de los 30 retornos diarios anteriores), se compra al abrir el día siguiente y se mantiene H días. H ∈ {1, 3, 5}. Una señal nueva durante una posición abierta extiende la salida. 50/50 de capital entre los dos activos. Referencia: comprar y mantener 50/50.

**H3. Financiación contraria.** Para BTC y ETH: si la media de las tasas de financiación de los últimos 3 días está por debajo del percentil 10 de esa misma media en los 365 días anteriores (mínimo 180 días de historia; sin historia suficiente no hay señal), se compra spot al abrir el día siguiente y se mantiene H días. H ∈ {3, 7, 14}. Extensión igual que H2. 50/50 de capital. Referencia: comprar y mantener 50/50.

**H4. Reversión semanal entre monedas.** Universo fijo: BTC ETH XRP BCH LTC EOS BNB XTZ LINK XLM ADA TRX XMR ETC NEO ATOM DASH ZEC ONT BAT VET DOGE QTUM IOTA ICX ZRX OMG ALGO WAVES MKR. Una moneda es elegible cuando tiene al menos 30 días de velas. Cada lunes (con datos hasta el cierre del domingo) se toman las 15 elegibles con mayor volumen en USDT de los 30 días anteriores y se compran por igual las k con peor retorno de 7 días; se mantiene una semana y se rehace. k ∈ {3, 5}. Variante con filtro: solo se invierte si BTC cierra el domingo por encima de su SMA100; si no, efectivo. Total 4 configuraciones. Si una moneda deja de cotizar mientras se tiene, sale a su último cierre con un recorte del 10 %. Referencias: comprar y mantener BTC, y cartera igual-ponderada de las 15 del filtro de volumen rebalanceada semanalmente sin costo.

## Selección y aprobación

1. En cada familia se elige la configuración con mejor Sharpe en Dev (anualizado con 365 días, retornos diarios).
2. Pasa Val si en Val tiene Sharpe > 0,5 y retorno neto > 0.
3. Solo las que pasan Val van al holdout, que se corre **una sola vez** (archivo de candado `holdout.lock`).
4. Se aprueba una señal solo si en el holdout cumple todo esto:
   - retorno neto > 0;
   - Sharpe ≥ 0,75;
   - Sharpe mayor que el de su referencia de comprar y mantener (en H4, mayor que las dos referencias);
   - retorno neto > 0 con costos ×2;
   - p < 0,05 tras corrección de Holm sobre las familias que llegan al holdout. Prueba: bootstrap estacionario (bloque medio 20 días, 5000 remuestreos, semilla 20261214) de H0 "Sharpe de la estrategia ≤ 0";
   - al menos 30 operaciones en el holdout (10 en H1).
5. Si nada se aprueba, el resultado es "no rentable" y no se integra nada en la app.

## Qué no se hace

- No se opera con dinero real ni se conecta ningún exchange.
- No se publica ninguna promesa de rentabilidad.

## Enmiendas

**2026-12-14, antes de correr nada.** Detalles que el texto dejaba abiertos, fijados sin haber visto resultados:
- Retornos de apertura a apertura: la posición decidida con el cierre de t gana el retorno de abrir t+1 a abrir t+2. El costo se cobra sobre el cambio de peso.
- En H1, H2 y H3 cada mitad (BTC y ETH) es 50 % fijo del capital; no se cobra el pequeño rebalanceo diario entre mitades.
- En H4 los pesos derivan durante la semana y el costo del lunes se cobra sobre la rotación real.
- Una operación es una entrada a una posición. En H4, cada moneda comprada que no se tenía la semana anterior.
- El Sharpe nulo del bootstrap se obtiene remuestreando los retornos diarios del holdout centrados en cero; p = proporción de Sharpe nulos ≥ Sharpe observado.
