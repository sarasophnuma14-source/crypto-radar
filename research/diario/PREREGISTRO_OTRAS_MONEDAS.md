# Pre-registro: carry de financiación en monedas no usadas

Escrito y subido antes de descargar los datos de estas monedas.

## Qué se prueba

Solo la variante ya congelada `C_financiacion_0.01`, sin cambiar nada: spot largo + perpetuo corto,
mitad del capital en cada pata, entrar si la media de 3 días de la financiación supera 0,01 % cada
8 h, salir si baja de 0. Costes del estudio diario: base (comisión 0,10 % spot y 0,05 % perpetuo más
0,04 % de deslizamiento por lado) y estrés (todo ×2). Cartera con el mismo peso por moneda cada día.

## Qué monedas (regla fijada de antemano)

Las 12 monedas con más capitalización el 1 de enero de 2020, quitando las 5 ya usadas (BTC, ETH,
XRP, BNB, SOL) y las que nunca tuvieron perpetuo USDT en Binance (por ejemplo BSV):

BCH, LTC, EOS, XLM, TRX, ADA, XTZ, LINK, XMR, ETC, ATOM, DASH

Se incluyen aunque luego las hayan retirado de Binance (XMR, por ejemplo): se usan los días en que
hay velas del spot y del perpetuo y financiación. Así se evita quedarse solo con las que sobrevivieron.

## Periodos

Los mismos años que antes, cada uno por separado y todos juntos:
- 2020-01 a 2022-12
- 2023-01 a 2026-05
- 2026-06 a 2026-11

La prueba se corre una sola vez.

## Criterios (todos deben cumplirse para llamarla rentable)

1. Retorno neto positivo con costes base en 2020-22 y en 2023-26/05.
2. Retorno neto no negativo con costes base en 2026-06 a 11.
3. Retorno neto positivo con costes de estrés en todo 2020-01 a 2026-11.
4. t de los retornos diarios de todo 2020-01 a 2026-11 mayor o igual a 2.

Se informa además, sin que cuente como criterio: rendimiento anual frente a una referencia de 4 %
al año (lo que pagaba una cuenta de ahorro en dólares), caída máxima, comprar y mantener las mismas
monedas, y el resultado de cada moneda.
