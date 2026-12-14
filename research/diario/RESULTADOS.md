# Búsqueda sin EMA 20: resumen honesto

Pre-registro: `PREREGISTRO.md` (subido antes de correr nada). Informe completo: `informe.md`.
Solo backtest con datos públicos de Binance. No se conectó ninguna llave ni se operó.

## Qué pasó el filtro

Solo la variante `C_financiacion_0.01`: comprar el spot y vender el perpetuo a la vez
(mitad del capital en cada pata), entrar cuando la financiación media de 3 días supera
0,01 % cada 8 h y salir cuando la media baja de 0. No apuesta a que el precio suba o baje:
cobra la financiación que pagan los que van largos en el perpetuo.

| Periodo | Retorno | Al año | Caída máx. | Operaciones | Acierto |
| --- | --- | --- | --- | --- | --- |
| Desarrollo 2023-01 a 2026-05 | +6,93 % | 1,98 % | 0,15 % | 33 | 66,7 % |
| Fuera de muestra 2020-01 a 2022-12 | +29,07 % | 8,89 % | 0,66 % | 40 | 72,5 % |
| Fuera de muestra 2026-06 a 2026-11 | +0,05 % | 0,11 % | 0,02 % | 0 cerradas | N/D |

Comprar y mantener los 5 pares: +381 % (caída 57 %) en desarrollo, +833 % (caída 79 %)
en 2020-22 y −19,5 % en 2026-06 a 11.

## Revisión antes de darlo por bueno

- Sin mirar el futuro: la señal del día k usa solo financiación con hora anterior al cierre
  de ese día, y la posición se abre en la apertura siguiente.
- Financiación cobrada: las tasas con hora entre la apertura de entrada (+60 s) y la apertura
  de salida (+60 s). Cuenta la liquidación de las 00:00 del día de salida; si se cierra justo
  a esa hora, en la práctica podría no cobrarse. Es un sesgo pequeño a favor.
- Signo: al vender el perpetuo se cobra cuando la tasa es positiva. Correcto.
- 2026: la financiación media fue de 0,002 % a 0,005 % cada 8 h, por debajo del umbral, así
  que solo BNB estuvo dentro (101 de 183 días). Por eso casi no hay resultado.
- En el walk-forward, las últimas ventanas (2025-10 en adelante) dan alrededor de 0 %.

## Lo que no está modelado

- Riesgo de liquidación o de margen en el perpetuo, y riesgo del exchange.
- El rendimiento del dinero mientras está sin usar.
- Costes de pedir prestado o de mover fondos entre spot y futuros.

## Conclusión

Pasa todos los criterios pre-registrados, pero gana poco y cada vez menos: unos 2 % al año
en 2023-26 y casi nada en la segunda mitad de 2026. Eso es menos que lo que paga hoy una
cuenta de ahorro en dólares. Las familias que apuestan a la dirección del precio
(Donchian y momentum) no superaron el umbral de Bonferroni (t de 1,4 a 2,1, se pedía 2,69).

El periodo 2026-06 a 2026-11 ya se había usado en las pruebas de la EMA 20, como avisa el
pre-registro. El periodo 2020-22 se usó en la prueba RETEST PLUS, pero con otras estrategias.

## Prueba con datos nuevos

- **Meses nuevos:** no hay. El archivo de financiación de Binance empieza en 2020-01 y todo hasta
  2026-11 ya se usó. La financiación reconstruida para diciembre de 2026 no pasó la validación
  fijada de antemano, así que esa prueba no se corrió (`PREREGISTRO_MESES_NUEVOS.md`).
- **12 monedas no usadas** (BCH, LTC, EOS, XLM, TRX, ADA, XTZ, LINK, XMR, ETC, ATOM, DASH, elegidas
  por capitalización del 1 de enero de 2020; `PREREGISTRO_OTRAS_MONEDAS.md`). Pasa los 5 criterios:

| Periodo | Retorno | Al año | Caída máx. | Operaciones | Comprar y mantener |
| --- | --- | --- | --- | --- | --- |
| 2020-01 a 2022-12 | +32,97 % | 9,96 % | 0,40 % | 77 | +229,6 % (caída 81,9 %) |
| 2023-01 a 2026-05 | +6,13 % | 1,76 % | 0,11 % | 52 | +59,7 % (caída 59,5 %) |
| 2026-06 a 2026-11 | +0,01 % | 0,01 % | 0,02 % | 3 | −24,2 % |
| Todo 2020-01 a 2026-11 | +41,13 % | 5,11 % | 0,40 % | 132 | +299,4 % (caída 81,9 %) |

Las 12 monedas ganan por separado (de +22 % a +51 % en casi 7 años). Con costes de estrés, todo el
periodo da +36,9 %, pero 2026-06 a 11 da −0,06 %.

Lectura: confirma en monedas nuevas lo que se vio antes. La ganancia es real pero pequeña y ha
bajado mucho: unos 10 % al año en 2020-22, menos de 2 % en 2023-26 y casi 0 en la segunda mitad de
2026. En conjunto, unos 5 % al año, apenas por encima de la referencia de 4 % de una cuenta de ahorro
en dólares, y sin contar el riesgo del exchange ni el de retirada de una moneda (XMR y EOS dejaron de
estar disponibles a mitad del periodo; la simulación simplemente deja de contarlas ese día).
