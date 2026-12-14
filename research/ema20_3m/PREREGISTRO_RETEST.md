# Pre-registro: EMA20 RETEST — CORE (especificación de la usuaria, 2026-12-14)

Se escribe y se sube **antes de correr la estrategia con datos reales**. La estrategia viene fijada por la usuaria y no
tiene nada que elegir ni optimizar, así que no hay walk-forward ni selección: se corre una sola vez tal cual.

## Qué se implementa

`radar/ema20/retest.py`: motor por velas con la máquina de estados, los parámetros y las reglas de la especificación sin
cambios (EMA 20 con semilla SMA, ATR 14 Wilder con semilla SMA de los primeros 14 TR, 3 velas previas opuestas, espera
máxima de 10 velas, penetración ≤ 0,5 ATR, pendiente de 5 velas ≥ 0,00005, SL en el extremo de la vela de retesteo
± 0,25 ATR, entrada de referencia en la apertura siguiente, TP a 2R, 60 velas de calentamiento, huecos que reinician).
No envía órdenes.

## Decisiones donde la especificación no dice nada (no cambian ninguna regla)

1. Orden dentro de la espera, el de la especificación: invalidación, luego expiración, luego retesteo.
2. Una vela que invalida o expira no se evalúa también como ruptura nueva: una transición por vela.
3. El "timestamp de ruptura" es la hora de apertura de la vela de ruptura (convención de Binance). La hora de
   confirmación es el cierre de la vela (apertura + 3 min − 1 ms).
4. En el backtest las velas se procesan al cerrar, así que ninguna señal es obsoleta (STALE solo aplica en vivo).
5. La EMA y el ATR se calculan de forma recursiva sobre todo el tramo continuo. Con el tope de 200 velas la diferencia
   es menor que 0,000002 % y no cambia ninguna señal.
6. Backtest: una posición por par a la vez; las señales que llegan con una operación abierta se cuentan y se ignoran.
   La operación sale solo por SL o TP (la especificación prohíbe salidas añadidas). Si una vela toca los dos, cuenta el
   SL. Si abre más allá del SL o del TP, se llena a la apertura.
7. Los cortos se simulan como en futuros perpetuos (sin financiación). Se informa aparte la parte solo LONG, que es la
   única que se puede hacer en spot.

## Datos y costes

Mismos pares, velas y periodos que `PREREGISTRO.md`: desarrollo 2023-01 a 2026-05, reservado 2026-06 a 2026-11.
Costes por lado: base spot (0,10 % + deslizamiento 0,02 % BTC/ETH, 0,04 % el resto), BNB (0,075 %), estrés (× 2) y
futuros (comisión taker 0,05 % + el mismo deslizamiento).

## Qué cuenta como rentable (todas a la vez, con costes base)

- Retorno neto positivo en desarrollo y en el periodo reservado.
- Factor de beneficio ≥ 1,10 y estadístico t ≥ 2 en el periodo reservado.
- No pierde más de la mitad de lo que gana con costes de estrés en el periodo reservado.
- Positiva en al menos 3 de los 5 pares en el periodo reservado.

Se informan también los costes de futuros, pero el veredicto se da con los costes base. No se cambia ningún parámetro
después de ver los resultados.
