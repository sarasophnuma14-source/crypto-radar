# Estrategia EMA 20 en 3 minutos: resultados

Generado 2026-12-14T01:54:59+00:00 · pares BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT · pre-registro `research/ema20_3m/PREREGISTRO.md`

## Veredicto: **NO RENTABLE**

- ❌ walk forward positivo
- ❌ holdout positivo
- ❌ factor beneficio holdout >= 1.10
- ❌ t stat holdout >= 2
- ❌ aguanta costes de estres
- ❌ positiva en >= 3 pares
- ❌ consistente en walk forward

## La estrategia tal cual (cruce del cierre con la EMA 20, sin filtros)

Desarrollo 2023-01 a 2026-05: retorno -100.0 %, 213752 operaciones, acierto 8.9 %, factor de beneficio 0.174, caída máxima 100.0 %.

Holdout 2026-06 a 2026-11: retorno -100.0 %, 31388 operaciones, acierto 7.6 %, factor de beneficio 0.13.

## Walk-forward (6 meses de entrenamiento, 3 de prueba)

Encadenado: **0.0 %** · ventanas positivas 0 de 12 · sin operar 12

| Prueba desde | Variante elegida | Entrenamiento | Prueba | Operaciones |
| --- | --- | --- | --- | --- |
| 2023-07 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2023-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-01 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-04 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-07 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2025-01 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2025-04 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2025-07 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2025-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2026-01 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2026-04 | SIN OPERAR | N/D | 0.0 % | 0 |

## Variante congelada: `retroceso|1h|trailing|atr0.25`

Cumple la condición de consistencia: no.

| Periodo | Costes | Retorno | Operaciones | Acierto | Factor de beneficio | t | Caída máx. | Pares positivos |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Desarrollo | base | -91.29 % | 8131 | 17.9 % | 0.465 | | 91.73 % | 0 |
| Desarrollo | bnb | -87.26 % | 8131 | 19.1 % | 0.525 | -17.65 | 88.06 % | 0 |
| Desarrollo | estres | -98.43 % | 8131 | 13.1 % | 0.262 | -43.46 | 98.46 % | 0 |
| Holdout | base | -23.87 % | 580 | 20.0 % | 0.456 | -6.67 | 24.37 % | 0 |
| Holdout | bnb | -19.87 % | 580 | 21.4 % | 0.524 | -5.33 | 20.74 % | 0 |
| Holdout | estres | -40.73 % | 580 | 14.8 % | 0.237 | -13.92 | 40.74 % | 0 |

## Las 10 mejores variantes en desarrollo

| Variante | Retorno | Operaciones | Acierto | FB | Caída máx. | Ventanas + |
| --- | --- | --- | --- | --- | --- | --- |
| retroceso|1h|trailing|atr0.25 | -91.29 % | 8131 | 17.9 % | 0.465 | 91.73 % | 0/12 |
| retroceso|1h|atr_1.5_3|atr0.25 | -92.09 % | 8750 | 33.0 % | 0.498 | 92.23 % | 0/12 |
| retroceso|ema200|trailing|atr0.25 | -93.69 % | 9615 | 18.5 % | 0.468 | 94.03 % | 0/12 |
| retroceso|ema200|atr_1.5_3|atr0.25 | -94.04 % | 10427 | 33.1 % | 0.501 | 94.15 % | 0/12 |
| cruce|1h|atr_1.5_3|atr0.25 | -94.45 % | 10374 | 33.4 % | 0.496 | 94.54 % | 0/12 |
| cruce|ema200|atr_1.5_3|atr0.25 | -94.65 % | 11070 | 33.7 % | 0.502 | 94.74 % | 0/12 |
| cruce|1h|trailing|atr0.25 | -95.11 % | 11926 | 18.2 % | 0.453 | 95.26 % | 0/12 |
| cruce|ema200|trailing|atr0.25 | -95.5 % | 12567 | 18.6 % | 0.466 | 95.66 % | 0/12 |
| retroceso|1h|atr_1_2|atr0.25 | -95.62 % | 11969 | 33.1 % | 0.368 | 95.67 % | 0/12 |
| retroceso|ninguno|atr_1.5_3|atr0.25 | -95.75 % | 12017 | 33.3 % | 0.5 | 95.83 % | 0/12 |

## Comparación: comprar y mantener

Desarrollo: {'BTCUSDT': 340.6, 'ETHUSDT': 65.19, 'SOLUSDT': 596.28, 'BNBUSDT': 189.31, 'XRPUSDT': 287.39}

Holdout: {'BTCUSDT': -19.09, 'ETHUSDT': -17.02, 'SOLUSDT': -11.98, 'BNBUSDT': -21.93, 'XRPUSDT': -29.26}

Costes por lado (comisión + deslizamiento): BTCUSDT 0.120 %, ETHUSDT 0.120 %, SOLUSDT 0.140 %, BNBUSDT 0.140 %, XRPUSDT 0.140 %

Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales.
