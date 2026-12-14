# Señales v3: informe

**Veredicto: ninguna señal queda aprobada.** Ninguna de las cuatro familias cumple todas las reglas fijadas en `PREREGISTRO.md`, así que no se integra nada en la app.

## Qué pasó en cada familia

| Familia | Elegida en Dev | Val | Holdout (jul 2024 a nov 2026) |
|---|---|---|---|
| H1 tendencia BTC/ETH | SMA50 | pasa (Sharpe 1,76) | +98 %, Sharpe 1,04, caída máx. −26 %, 45 entradas. p = 0,063 (Holm 0,19). **No aprobada**: no alcanza significancia. |
| H2 reversión tras caída fuerte | mantener 1 día | pasa (Sharpe 1,02) | −21 %, Sharpe −0,73. **Rechazada.** |
| H3 financiación negativa | mantener 3 días | pasa (Sharpe 0,97) | +20 %, Sharpe 0,43. **Rechazada** (Sharpe < 0,75, p Holm 0,37). |
| H4 reversión semanal entre monedas | k=3 con filtro | no pasa (Sharpe −0,77) | no se probó. |

Referencias en el holdout: comprar y mantener 50/50 BTC/ETH −29 % (Sharpe 0,01); BTC −4 % (0,18); cartera igual-ponderada de 15 monedas −12 % (0,23).

## Cómo leer H1

La tendencia con SMA50 fue la única que ganó dinero de forma clara en el holdout, sobre todo porque salió del mercado en las caídas. Aun así:
- con 2 años y medio de datos, un resultado así sale por azar alrededor de 1 vez de cada 16 (p = 0,063), y tras corregir por haber probado tres familias, 1 de cada 5;
- el holdout ya se había mirado en estudios anteriores;
- en 2020-2022 la misma regla ganó por subirse a un mercado alcista.

Es una pista para seguir mirando en vivo con dinero de papel, no una ventaja demostrada.

## Archivos

- `PREREGISTRO.md`: reglas fijadas antes de ver resultados (commits 1cab6f5 y de762de).
- `run.py`: el cálculo. `devval.json` y `holdout.json`: resultados. `holdout.lock`: prueba de que el holdout se corrió una vez.
- Datos: velas diarias spot y financiación de `data.binance.vision`, sin huecos internos.
