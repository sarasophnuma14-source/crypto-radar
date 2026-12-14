# EMA 20 en 3 minutos: conclusión con datos reales

Corrido el 2026-12-14 con las velas de 3 minutos del archivo público de Binance (5 pares, 2023-01 a 2026-11, sumas
SHA-256 verificadas). Costes base por lado: 0,12 % en BTC y ETH, 0,14 % en SOL, BNB y XRP.

## Veredicto: NO RENTABLE. No se recomienda operarla.

| Estudio | Desarrollo 2023-01 a 2026-05 | Walk-forward encadenado | Holdout 2026-06 a 2026-11 (una sola vez) |
| --- | --- | --- | --- |
| Tal cual (cruce, sin filtros) | −100 %, 213 752 operaciones, acierto 8,9 % | n/a | −100 %, 31 388 operaciones |
| v1, mejor de 48 (`retroceso|1h|trailing|atr0.25`) | −91 % | 0 % (ninguna variante ganó en entrenamiento) | −23,9 %, 580 operaciones, acierto 20 %, factor 0,46, caída máx. 24,4 % |
| v2, mejor de 48 (`retroceso|1h|atr_2_6|atr0.75|eeuu`) | +4,8 % en 3,4 años, 124 operaciones | −15,4 % | −0,3 %, 4 operaciones, acierto 25 %, caída máx. 0,8 % |

Comprar y mantener en el holdout: entre −12 % (SOL) y −29 % (XRP).

## Por qué no funciona

- El cruce de la EMA 20 en 3 minutos no predice nada: el retorno de las velas siguientes a la señal es igual o menor que
  el de una vela cualquiera, a 3 minutos, 15 minutos, 1 hora, 4 horas y 24 horas.
- La ganancia bruta por operación (antes de costes) está entre −0,003 % y +0,02 %; el coste de ida y vuelta es 0,24 %
  a 0,28 %. Cuanto más opera, más pierde.
- Las mejoras de v2 reducen las pérdidas porque casi no operan, no porque ganen: el walk-forward pierde 15 % y el
  holdout tiene solo 4 operaciones, que no prueban nada.

## EMA20 RETEST — CORE (especificación de la usuaria, mismo día)

Implementada tal cual, sin cambiar parámetros (`radar/ema20/retest.py`, 20 pruebas en `tests/test_ema20_retest.py`,
pre-registro `PREREGISTRO_RETEST.md` subido antes de correrla). Veredicto: **NO RENTABLE**.

| Periodo (costes base, LONG y SHORT) | Retorno | Operaciones | Acierto | Factor | Caída máx. |
| --- | --- | --- | --- | --- | --- |
| Desarrollo 2023-01 a 2026-05 | −99,9 % | 16 426 | 26,0 % | 0,26 | 99,9 % |
| Reservado 2026-06 a 2026-11 | −66,1 % | 1 993 | 21,6 % | 0,19 | 66,1 % |

Con comisiones de futuros (0,05 %) pierde 50 % en el reservado; solo LONG pierde 43 %. El stop queda a una distancia
mediana de 0,18 % a 0,21 % del precio, menor que el coste de ida y vuelta (0,24 % a 0,28 %): cada operación paga más de
1R en costes. Antes de costes el resultado medio es +0,02R en desarrollo y −0,06R en el reservado, es decir, no hay
ventaja ni siquiera sin comisiones. Informe completo: `informe_retest.md`. El indicador de Pine Script y la prueba de
paridad no se hicieron: TradingView no se puede compilar desde aquí y la estrategia no tiene ventaja que justifique
llevarla a alertas.

## EMA20 RETEST PLUS (intento de hacerla rentable, mismo día)

48 variantes pre-registradas (`PREREGISTRO_RETEST_PLUS.md`, commit c6fbaea, antes de correrlas): 15 min, 1 h y 4 h,
solo largos, EMA 200, SL 1 ATR, 3R y un riesgo mínimo de 3 veces el coste. Búsqueda solo en 2023-01 a 2026-05.
Veredicto: **NO RENTABLE**.

- Walk-forward encadenado: −22,6 % (2 de 12 ventanas positivas).
- Elegida: `4h|long|ninguna|sl1.0|3R`. En desarrollo +21,9 % en 3,4 años (192 operaciones), pero t = 1,29, lejos de
  3,08 que exige la corrección por 48 variantes.
- 2026-06 a 2026-11: −12,8 %, 33 operaciones, acierto 12,1 %, caída máx. 15,0 %.
- 2020-01 a 2022-12 (nunca usado antes): +49,9 %, 172 operaciones, acierto 33,1 %, caída máx. 29,3 %. Comprar y mantener
  ganó entre 76 % y 1696 % en ese periodo: la variante solo compra y gana cuando el mercado sube, menos que mantener.
- t de los dos periodos fuera de muestra juntos: 1,49 (se pedía 2).

Informe completo: `informe_retest_plus.md`.

## Notas de método

- v2 se diseñó después de ver el desarrollo de v1 y se fijó por escrito (`PREREGISTRO_V2.md`, commit b25d31b) antes de
  correr el holdout de cualquiera de las dos.
- La primera corrida de v2 falló al escribir el informe, después de congelar la variante y de calcular el holdout. Se
  corrigió ese error (la estrategia base no está entre las variantes de v2) y se volvió a correr. La selección es
  determinista y salió igual; no se cambió ninguna regla.
- Informes completos: `informe_v1.md` e `informe_v2.md`. Para repetirlo: `python3 main.py ema20 v1` y
  `python3 main.py ema20 v2`.

Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales.
