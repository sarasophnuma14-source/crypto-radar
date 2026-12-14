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

## Notas de método

- v2 se diseñó después de ver el desarrollo de v1 y se fijó por escrito (`PREREGISTRO_V2.md`, commit b25d31b) antes de
  correr el holdout de cualquiera de las dos.
- La primera corrida de v2 falló al escribir el informe, después de congelar la variante y de calcular el holdout. Se
  corrigió ese error (la estrategia base no está entre las variantes de v2) y se volvió a correr. La selección es
  determinista y salió igual; no se cambió ninguna regla.
- Informes completos: `informe_v1.md` e `informe_v2.md`. Para repetirlo: `python3 main.py ema20 v1` y
  `python3 main.py ema20 v2`.

Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales.
