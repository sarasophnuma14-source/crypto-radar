# Estrategia EMA 20 en 3 minutos: resultados (familia v2, mejoras)

Generado 2026-12-14T01:58:42+00:00 · pares BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT · pre-registro `research/ema20_3m/PREREGISTRO_V2.md`

## Veredicto: **NO RENTABLE**

- ❌ walk forward positivo
- ❌ holdout positivo
- ❌ factor beneficio holdout >= 1.10
- ❌ t stat holdout >= 2
- ❌ aguanta costes de estres
- ❌ positiva en >= 3 pares
- ✅ consistente en walk forward

## La estrategia tal cual (cruce del cierre con la EMA 20, sin filtros)

Desarrollo 2023-01 a 2026-05: retorno -100.0 %, 213752 operaciones, acierto 8.9 %, factor de beneficio 0.174, caída máxima 100.0 %.

Holdout 2026-06 a 2026-11: retorno -100.0 %, 31388 operaciones, acierto 7.6 %, factor de beneficio 0.13.

## Walk-forward (6 meses de entrenamiento, 3 de prueba)

Encadenado: **-15.44 %** · ventanas positivas 2 de 12 · sin operar 6

| Prueba desde | Variante elegida | Entrenamiento | Prueba | Operaciones |
| --- | --- | --- | --- | --- |
| 2023-07 | retroceso|1h|tiempo_80|atr0.50|todas | 4.09 % | 0.4 % | 46 |
| 2023-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-01 | retroceso|4h|ema1h|atr0.50|todas | 6.05 % | -6.36 % | 78 |
| 2024-04 | retroceso|1h|ema1h|atr0.50|todas | 2.21 % | -2.67 % | 28 |
| 2024-07 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2024-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2025-01 | retroceso|4h|ema1h|atr0.50|todas | 6.38 % | -5.92 % | 61 |
| 2025-04 | cruce|4h|ema1h|atr0.75|todas | 13.41 % | -2.38 % | 6 |
| 2025-07 | retroceso|1h|tiempo_80|atr0.50|eeuu | 1.69 % | 0.62 % | 8 |
| 2025-10 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2026-01 | SIN OPERAR | N/D | 0.0 % | 0 |
| 2026-04 | SIN OPERAR | N/D | 0.0 % | 0 |

## Variante congelada: `retroceso|1h|atr_2_6|atr0.75|eeuu`

Cumple la condición de consistencia: sí.

| Periodo | Costes | Retorno | Operaciones | Acierto | Factor de beneficio | t | Caída máx. | Pares positivos |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Desarrollo | base | 4.81 % | 124 | 37.1 % | 1.175 | | 6.33 % | 4 |
| Desarrollo | bnb | 6.16 % | 124 | 37.1 % | 1.215 | 0.92 | 5.84 % | 4 |
| Desarrollo | estres | -2.13 % | 124 | 36.3 % | 0.983 | -0.08 | 8.87 % | 1 |
| Holdout | base | -0.34 % | 4 | 25.0 % | 0.729 | -0.25 | 0.83 % | 1 |
| Holdout | bnb | -0.3 % | 4 | 25.0 % | 0.757 | -0.22 | 0.81 % | 1 |
| Holdout | estres | -0.57 % | 4 | 25.0 % | 0.597 | -0.43 | 0.94 % | 0 |

## Las 10 mejores variantes en desarrollo

| Variante | Retorno | Operaciones | Acierto | FB | Caída máx. | Ventanas + |
| --- | --- | --- | --- | --- | --- | --- |
| retroceso|4h|ema1h|atr0.75|todas | 12.28 % | 119 | 25.2 % | 1.319 | 6.98 % | 3/12 |
| retroceso|1h|tiempo_80|atr0.75|eeuu | 12.19 % | 114 | 39.5 % | 1.396 | 5.22 % | 5/12 |
| retroceso|4h|tiempo_80|atr0.75|eeuu | 7.74 % | 81 | 32.1 % | 1.326 | 5.37 % | 3/12 |
| retroceso|1h|ema1h|atr0.75|todas | 5.54 % | 146 | 28.1 % | 1.159 | 11.66 % | 5/12 |
| retroceso|1h|atr_2_6|atr0.75|eeuu | 4.81 % | 124 | 37.1 % | 1.175 | 6.33 % | 7/12 |
| retroceso|1h|atr_2_6|atr0.75|todas | 3.94 % | 198 | 34.8 % | 1.1 | 6.49 % | 7/12 |
| retroceso|4h|ema1h|atr0.75|eeuu | 3.48 % | 76 | 23.7 % | 1.15 | 5.2 % | 3/12 |
| cruce|1h|tiempo_80|atr0.75|eeuu | 1.1 % | 124 | 36.3 % | 1.033 | 6.85 % | 5/12 |
| retroceso|1h|tiempo_80|atr0.75|todas | 0.79 % | 187 | 33.2 % | 1.078 | 10.48 % | 5/12 |
| retroceso|4h|atr_2_6|atr0.75|eeuu | 0.45 % | 91 | 30.8 % | 1.053 | 6.64 % | 4/12 |

## Comparación: comprar y mantener

Desarrollo: {'BTCUSDT': 340.6, 'ETHUSDT': 65.19, 'SOLUSDT': 596.28, 'BNBUSDT': 189.31, 'XRPUSDT': 287.39}

Holdout: {'BTCUSDT': -19.09, 'ETHUSDT': -17.02, 'SOLUSDT': -11.98, 'BNBUSDT': -21.93, 'XRPUSDT': -29.26}

Costes por lado (comisión + deslizamiento): BTCUSDT 0.120 %, ETHUSDT 0.120 %, SOLUSDT 0.140 %, BNBUSDT 0.140 %, XRPUSDT 0.140 %

Solo investigación con datos históricos. No es asesoría financiera y no conecta órdenes reales.
