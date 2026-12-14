# Pre-registro: carry de financiación con datos nuevos

Escrito y subido antes de mirar ningún resultado de la estrategia en el periodo nuevo.

## Qué se prueba

Solo la variante ya congelada `C_financiacion_0.01` (`seleccion_congelada.json`), sin cambiar nada:
spot largo + perpetuo corto, mitad del capital en cada pata, entrar si la media de 3 días de la
financiación supera 0,01 % cada 8 h, salir si baja de 0, mismos costes (base y estrés), mismos 5 pares.

## Qué datos nuevos hay

- Todos los meses con perpetuo y financiación en el archivo público de Binance ya se usaron:
  2020-01 a 2022-12, 2023-01 a 2026-05 y 2026-06 a 2026-11. El archivo de financiación empieza en
  2020-01; antes no hay perpetuos USDT en el archivo.
- Lo único sin usar son los días de diciembre de 2026 publicados hasta hoy: velas diarias del
  perpetuo del 1 al 12 de diciembre y del spot del 1 al 13.
- La financiación de diciembre aún no está en el archivo, y la API pública de Binance no se puede
  usar desde aquí. Se reconstruye con la fórmula publicada por Binance a partir del índice de prima
  (velas de 1 minuto): F = P + limitar(I − P, −0,05 %, +0,05 %), con I = 0,01 % por 8 h y P la media
  ponderada en el tiempo (pesos 1, 2, …, n) del índice de prima en las 8 h anteriores a cada cobro.

## Validación de la reconstrucción (antes de usarla)

Se compara la financiación reconstruida con la real en 2026-09 a 2026-11 (meses ya usados; solo se
usan para comprobar la fórmula, no la estrategia). Se acepta si, para los 5 pares juntos:
- error absoluto medio ≤ 0,001 % por cobro, y
- correlación ≥ 0,9.
Si no se cumple, la prueba no se corre y se informa así.

## Periodo y lectura del resultado

- Periodo de prueba: retornos del 2026-12-01 al último día con velas de los dos mercados (12 de
  diciembre como máximo). Hasta el 30 de noviembre se usa la financiación real; desde el 1 de
  diciembre, la reconstruida.
- Se corre una sola vez, con costes base y de estrés, y se compara con comprar y mantener.
- Se declara de antemano que unos 11 días no bastan para confirmar ni para descartar la estrategia.
  Solo una pérdida neta mayor que el coste de una entrada y salida completa se tomará como aviso.

## Resultado (añadido después)

La reconstrucción no pasó la validación: error absoluto medio 0,0018 % por cobro (límite 0,001 %)
y correlación 0,78 (mínimo 0,9), en 1.360 cobros de 2026-09 a 2026-11 (`validacion_prima.json`,
script `reconstruir_financiacion.py`). Tal como se fijó arriba, la prueba de diciembre no se corrió
y la fórmula no se ajustó después de ver el fallo.

Datos reales nuevos que harían falta: el archivo mensual de financiación de diciembre de 2026, que
Binance publica normalmente a principios del mes siguiente.
