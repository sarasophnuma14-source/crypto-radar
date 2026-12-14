# Pre-registro: estrategias diarias sin EMA (Crypto Radar)

Fecha: 2026-12-14. Pedido de la usuaria: buscar otra estrategia, sin la EMA 20, y descartar todo lo que ya se usó. Este
documento se sube **antes de descargar o correr nada** de estas familias.

## Qué se descarta

Nada de lo ya probado: ni la EMA 20, ni EMA20 RETEST, ni sus variantes (v1, v2, CORE y PLUS), ni ninguna media móvil.
Tampoco las velas de 3 minutos: todo aquí es diario, para que los costes pesen poco.

## Familias y variantes (14, fijas)

Señal con el cierre diario, ejecución en la apertura del día siguiente. Cartera de partes iguales entre los pares con
datos ese día. Solo compras en spot (A y B); C es neutral al mercado.

| Familia | Regla | Variantes |
| --- | --- | --- |
| A. Ruptura de Donchian | Compra cuando el cierre supera el máximo de los N días anteriores; vende cuando cae bajo el mínimo de los M días anteriores | (N, M) = (20, 10), (55, 20), (100, 50) × con y sin ajuste de volatilidad = 6 |
| B. Momentum de serie temporal | Comprado si el retorno de los últimos L días es positivo, si no en efectivo; se revisa cada lunes | L = 30, 90, 180 × con y sin ajuste de volatilidad = 6 |
| C. Cobro de financiación | Compra spot y vende el perpetuo por igual (sin exposición al precio) cuando la financiación media de los últimos 3 días supera el umbral; sale cuando la media es negativa | umbral 0 % y 0,01 % por periodo de 8 h = 2 |

Ajuste de volatilidad: peso = mín(1; 40 % anual ÷ volatilidad realizada de 30 días). En C la mitad del capital va al
spot y la mitad queda como garantía del corto (sin apalancamiento).

## Costes (por lado, sobre lo que se mueve)

Spot: comisión 0,10 % + deslizamiento 0,02 % en BTC y ETH, 0,04 % en el resto. Perpetuo: 0,05 % + el mismo
deslizamiento. Escenario de estrés: todo × 2. La financiación se cobra o se paga según el signo real.

## Búsqueda (solo 2023-01 a 2026-05)

Walk-forward de 6 meses de entrenamiento y 3 de prueba. En cada ventana se elige la variante con mejor estadístico t de
los retornos diarios en entrenamiento, si su retorno es positivo; si no, la ventana queda en efectivo. Selección final:
la de mejor t en todo el desarrollo entre las que ganan en al menos la mitad de las ventanas de prueba. Se congela en
`seleccion_congelada.json` antes de cargar ningún dato fuera del desarrollo.

## Evaluación fuera de muestra (una sola vez)

1. **2018-01 a 2019-12**: nunca se ha descargado ni mirado. Pares disponibles: BTC, ETH, BNB y XRP (SOL no existía).
   Si la elegida es de la familia C, que necesita perpetuos (empezaron a finales de 2019), se usa en su lugar
   2020-01 a 2022-12, donde nunca se ha probado una estrategia de financiación.
2. **2026-06 a 2026-11**: ya se usó para las pruebas de la EMA 20 y sé que fue bajista. Se informa, pero la prueba
   limpia es la 1.

## Qué cuenta como rentable (todas a la vez, con costes base)

- Walk-forward encadenado positivo.
- Corrección por 14 variantes (Bonferroni): t de los retornos diarios de la elegida en todo el desarrollo ≥ 2,69.
- Retorno neto positivo en los dos periodos fuera de muestra, también con costes de estrés en el periodo 1.
- t de los retornos diarios en los dos periodos fuera de muestra juntos ≥ 2.

Aparte se compara con comprar y mantener (misma cartera de partes iguales): retorno, caída máxima y relación
retorno/volatilidad. No se prueban más variantes después de ver los resultados fuera de muestra.
