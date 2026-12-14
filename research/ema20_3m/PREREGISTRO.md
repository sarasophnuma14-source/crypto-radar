# Pre-registro: estrategia EMA 20 en velas de 3 minutos

Fecha: 2026-12-14. Este documento se escribe y se sube **antes de ver cualquier resultado con datos reales**. Fija qué se
prueba, cómo se elige y qué cuenta como "rentable", para que no se pueda ajustar la estrategia hasta que el pasado se vea
bien.

## Datos

- Binance Spot, velas de 3 minutos, archivo público `data.binance.vision` (meses completos, con su suma SHA-256).
- Pares: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT (los de más liquidez; en monedas pequeñas el deslizamiento real a
  3 minutos es mucho mayor del que se puede modelar).
- Periodo de **desarrollo**: 2023-01 a 2026-05. Periodo **reservado (holdout)**: 2026-06 a 2026-11. El holdout no se mira
  hasta que la configuración final esté congelada en `seleccion_congelada.json` y subida al repositorio.

## Ejecución simulada

- Solo compras en spot (sin cortos ni apalancamiento, igual que el resto de Crypto Radar).
- La señal se calcula con la vela cerrada y se ejecuta en la **apertura de la vela siguiente**.
- Stop y objetivo se revisan dentro de cada vela, también en la de entrada. Si una vela toca los dos, se asume que tocó
  primero el stop. Si la vela abre más allá del stop, se ejecuta al precio de apertura.
- Costes por lado: comisión 0,10 % (tarifa normal de Binance) + deslizamiento 0,02 % en BTC y ETH, 0,04 % en el resto.
  Escenarios extra: "BNB" (comisión 0,075 %) y "estrés" (costes × 2).
- Cada par usa su propia parte del capital (1/5) y está siempre todo dentro o todo fuera.

## Variantes (48, fijas)

| Parámetro | Valores |
| --- | --- |
| Entrada | `cruce`: el cierre cruza por encima de la EMA 20 · `retroceso`: tendencia (EMA 20 > EMA 50 y EMA 20 subiendo), el mínimo toca la EMA 20 (± 0,25 ATR) y la vela cierra verde por encima de ella |
| Filtro de tendencia | ninguno · `ema200`: cierre sobre la EMA 200 de 3 min · `1h`: cierre sobre la EMA 400 de 3 min (≈ EMA 20 de 1 hora) y esta subiendo |
| Salida | `cruce`: cierre bajo la EMA 20 · `atr_1_2`: stop 1 ATR, objetivo 2 ATR · `atr_1.5_3`: stop 1,5 ATR, objetivo 3 ATR · `trailing`: stop inicial 1,5 ATR y salida cuando el cierre cae 0,5 ATR bajo la EMA 20 |
| Volatilidad mínima | ninguna · ATR(14) ≥ 0,25 % del precio (para que el movimiento esperado cubra los costes) |

El stop inicial usa el ATR de la vela de la señal. Las salidas ATR tienen además un límite de 60 velas (3 horas). La estrategia "base", la que se pidió tal cual, es
`cruce / ninguno / cruce / ninguna`.

## Validación

1. **Walk-forward** dentro del desarrollo: 6 meses de entrenamiento, 3 meses de prueba, avanzando de 3 en 3 meses. En
   cada ventana se elige la variante con mayor retorno neto (suma de log-retornos de la cartera) en entrenamiento, entre
   las que tengan al menos 100 operaciones. Si ninguna gana dinero en entrenamiento, esa ventana de prueba queda **sin
   operar**. Se informa la cadena de ventanas de prueba.
2. **Selección final**: la variante con mayor retorno neto en todo el desarrollo, entre las que tengan beneficio en al
   menos la mitad de las ventanas de prueba del walk-forward. Se congela en `seleccion_congelada.json`. El programa
   (`radar/ema20/study.py`) escribe ese archivo antes de cargar una sola vela del holdout; las fases 1 y 2 nunca leen
   los meses reservados. Si ninguna variante cumple la condición, se congela la de mayor retorno y el veredicto no puede
   ser "rentable".
3. **Holdout**: la variante congelada se corre una sola vez en 2026-06 a 2026-11.

## Qué cuenta como rentable (todas a la vez)

- Retorno neto positivo en el walk-forward encadenado y en el holdout, con costes base.
- Factor de beneficio ≥ 1,10 en el holdout.
- Estadístico t de las operaciones del holdout ≥ 2 (la media por operación no es ruido).
- Sigue positiva en el holdout con costes de estrés, o al menos no pierde más de la mitad que gana en base.
- Positiva en al menos 3 de los 5 pares en el holdout.

Si no cumple, el veredicto es **NO RENTABLE**, se dice así y se recomienda no operarla. No se añaden variantes nuevas
después de ver el holdout.
