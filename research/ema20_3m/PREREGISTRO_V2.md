# Pre-registro v2: mejoras a la estrategia EMA 20 en 3 minutos

Fecha: 2026-12-14. Se escribe y se sube **antes de correr el holdout** (2026-06 a 2026-11) de v1 o de v2. Nadie ha
visto todavía ninguna vela de esos seis meses en un resultado.

## Por qué existe v2

Con los datos reales del periodo de desarrollo (2023-01 a 2026-05), las 48 variantes de v1 pierden entre 91 % y 100 %
con costes base, y ninguna gana en una sola de las 12 ventanas de prueba del walk-forward. La ganancia bruta media por
operación (antes de costes) está entre −0,003 % y +0,02 %, frente a un coste de ida y vuelta de 0,24 % a 0,28 %.
Además, el retorno de las velas siguientes a un cruce de la EMA 20 es igual o menor que el retorno medio de cualquier
vela (1, 5, 20, 80 y 480 velas después): el cruce no predice nada por sí solo.

Conclusión de desarrollo: la única forma de que los costes no se coman todo es operar mucho menos y mantener más tiempo,
solo cuando hay tendencia de fondo y volatilidad suficiente. v2 prueba exactamente eso, con la entrada en 3 minutos.

## Variantes (48, fijas)

| Parámetro | Valores |
| --- | --- |
| Entrada | `cruce` y `retroceso`, iguales que en v1 |
| Filtro de tendencia | `1h` (igual que v1) · `4h`: cierre sobre la EMA 1600 de 3 min (≈ EMA 20 de 4 horas) y esta subiendo respecto a 80 velas antes |
| Salida | `ema1h`: stop 2 ATR y salida cuando el cierre cae bajo la EMA 400 · `tiempo_80`: stop 2 ATR y salida a las 80 velas (4 horas) · `atr_2_6`: stop 2 ATR, objetivo 6 ATR, máximo 240 velas (12 horas) |
| Volatilidad mínima | ATR(14) ≥ 0,50 % · ≥ 0,75 % del precio |
| Horario de entrada | todas las horas · solo de 13:00 a 21:00 UTC (sesión de EE. UU.) |

Calentamiento: 3200 velas antes de operar. Ejecución, costes, pares y capital: idénticos a v1.

## Validación y criterio de rentable

Idénticos a `PREREGISTRO.md`: mismo walk-forward 6/3 meses, mínimo 100 operaciones en entrenamiento, misma selección
final y congelación antes del holdout, el holdout una sola vez y los mismos cinco criterios a la vez.

Como v2 se diseñó mirando los resultados de desarrollo de v1, el walk-forward de v2 dentro del desarrollo es menos
limpio que el de v1. Por eso el holdout es la prueba que decide. Se informan los dos estudios, v1 y v2, completos. No se
añaden más variantes ni familias después de ver el holdout.
