# Pre-registro: EMA20 RETEST PLUS (intento de hacerla rentable)

Fecha: 2026-12-14. Pedido de la usuaria: "Hazlo rentable". Aquí sí se cambian reglas y parámetros, fuera de la versión
CORE (que queda igual en `radar/ema20/retest.py`). Este documento se sube **antes de correr ninguna variante**.

## Lo que ya se sabe y por qué se cambia esto

CORE pierde porque el stop mediano (0,18 % a 0,21 % del precio) es menor que el coste de ida y vuelta (0,24 % a 0,28 %)
y porque antes de costes no tiene ventaja (acierta 31-34 % con objetivo 2R; el equilibrio es 33,3 %). Las variantes
buscan stops mucho más amplios que el coste (temporalidades mayores y un riesgo mínimo) y operar a favor de la tendencia.

## Variantes (48, fijas)

El patrón es el de CORE (3 velas opuestas, ruptura, espera de 10 velas, retesteo ≤ 0,5 ATR, rechazo, pendiente de 5 velas
≥ 0,00005, entrada en la apertura siguiente), aplicado a velas agregadas desde las de 3 minutos.

| Parámetro | Valores |
| --- | --- |
| Temporalidad | 15 minutos · 1 hora · 4 horas |
| Lados | ambos · solo LONG |
| Tendencia | ninguna · a favor de la EMA 200 de la misma temporalidad (LONG solo con cierre sobre ella, SHORT solo bajo ella) |
| Buffer del SL | 0,25 ATR (CORE) · 1,0 ATR |
| Objetivo | 2R (CORE) · 3R |

Reglas fijas para todas: 200 velas de calentamiento; se descarta la señal si el SL queda a menos de 3 veces el coste de
ida y vuelta con costes base (≈ 0,72 % en BTC y ETH, 0,84 % en el resto), para que los costes no pasen de 1/3 del
riesgo. Una posición por par; sale solo por SL o TP, revisados en las velas de la temporalidad (si una vela toca los
dos, cuenta el SL). Cortos simulados como futuros sin financiación. Mismos pares, costes y escenarios que antes.

## Búsqueda (solo 2023-01 a 2026-05)

Walk-forward de 6 meses de entrenamiento y 3 de prueba. En cada ventana se elige la variante con mayor retorno neto en
entrenamiento entre las que tengan al menos 30 operaciones; si ninguna gana, la ventana no opera. Selección final: la
de mayor retorno en todo el desarrollo entre las que ganan en al menos la mitad de las ventanas de prueba. Se congela en
`seleccion_congelada_retest_plus.json` antes de cargar ningún dato fuera del desarrollo.

## Dos evaluaciones fuera de muestra, una sola vez cada una

1. **2026-06 a 2026-11.** Aviso: este periodo ya se usó para evaluar CORE, v1 y v2, así que sé que fue bajista (comprar y
   mantener perdió 12 % a 29 %). No se usa para elegir nada, pero no es tan limpio como la primera vez.
2. **2020-01 a 2022-12.** Nunca se ha descargado ni mirado. Cubre el alza de 2021 y la caída de 2022. Es la prueba limpia.

## Qué cuenta como rentable (todas a la vez, con costes base)

- Walk-forward encadenado positivo.
- Corrección por haber probado 48 variantes (Bonferroni): estadístico t de la variante elegida en todo el desarrollo
  ≥ 3,08 (p de una cola < 0,05 / 48).
- 2026-06 a 2026-11: retorno positivo, factor de beneficio ≥ 1,10, positiva en al menos 3 de 5 pares y no pierde más
  de la mitad de lo que gana con costes de estrés.
- 2020-01 a 2022-12: retorno positivo y factor de beneficio ≥ 1,10.
- Los dos periodos fuera de muestra juntos: estadístico t ≥ 2.

Si no cumple todo, el veredicto es NO RENTABLE y se dice así. No se prueban más variantes después de ver los resultados.
