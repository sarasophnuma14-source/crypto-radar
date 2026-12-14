# Pendientes y riesgos conocidos

Estado al 2026-12-14. **El proyecto no está terminado**: quedan puntos críticos.

## Críticos

| # | Pendiente | Por qué importa | Qué hace falta |
| --- | --- | --- | --- |
| 1 | La estrategia no supera la validación fuera de muestra (−18,6 % en 2024-2026, walk-forward −29,4 %). La investigación pre-registrada de 23 estrategias clásicas tampoco encontró ventaja (`research/edge/INFORME_VENTAJA.md`) | Las señales de compra no tienen ventaja demostrada | No operar con estas señales; si se sigue investigando, paper trading hacia adelante; no vender con cifras de rentabilidad |
| 2 | Pesos del puntaje sin validación estadística (correlación de rango negativa dentro y fuera de muestra) | El orden del ranking no anticipa mejores resultados | Rediseñar o reponderar las familias y validarlo en un periodo nuevo |
| 3 | Correo programado, sin probar con un proveedor real | La confirmación de correo, la recuperación de contraseña, los comprobantes y los avisos de renovación están hechos y probados con un envío simulado (`radar/mailer.py`, pruebas T18). Sin `PUBLIC_URL`, `MAIL_FROM` y Resend o SMTP siguen apagados, y el admin vuelve a ser de quien registre primero su correo | Cuenta en Resend (o SMTP) con el dominio verificado, poner las variables en Render y hacer una prueba real de registro y recuperación |
| 4 | Cobro en cripto sin probar con un comercio real | Desde 2.2.0 el medio principal es cripto (NOWPayments); Wompi queda opcional y apagado sin claves. El código verifica la firma IPN y reconsulta el pago en la API, pero solo se probó con respuestas simuladas | Cuenta de NOWPayments con billetera de cobro, `NOWPAYMENTS_API=sandbox` y un pago de prueba en el sandbox; luego quitar esa variable y hacer un pago real pequeño |
| 4b | La web de ventas promete un precio de fundador (US$12) y 7 días de prueba | El código cobra US$19 y no tiene periodo de prueba | Decidir si se implementan o se quitan de la web antes de cobrar |

## Importantes

| # | Pendiente | Detalle |
| --- | --- | --- |
| 5 | Cobro recurrente no automático | Cada pago da 30 o 365 días. Ya se avisa por correo 7 días y 1 día antes de vencer y el día que vence, y renovar antes suma los días. El cargo automático necesita guardar el medio de pago en Wompi (tokenización y aceptación del usuario) y probarlo en el sandbox con una cuenta de comercio real |
| 6 | Sesgo de supervivencia residual en el backtest | Faltan las monedas que Binance borró por completo de la API |
| 7 | Términos y política de datos solo en borrador; sin facturación electrónica | Borradores en `docs/legal/` (Ley 1480 y Ley 1581), sin publicar. Faltan los datos de quien vende, la revisión de un abogado, la casilla de aceptación en el registro y la decisión de un contador sobre la factura electrónica (DIAN) |
| 8 | El repositorio es público | La estrategia y el código de pagos son visibles (AUDIT_REPORT X7). Pasarlo a privado es decisión del dueño |
| 9 | Datos on-chain y de ballenas | No hay fuente gratuita verificable: se muestran como N/D |
| 10 | El planificador duerme 20 min tras un escaneo fallido | También retrasa la vigilancia de precio en ese lapso (AUDIT_REPORT O4) |
| 11 | Límites de intentos en memoria | Se reinician al reiniciar el servicio y no se comparten entre varias instancias |
| 12 | Cifras de memecoins en la web de ventas | La prueba "a ciegas" se miró antes del ajuste final; la tarjeta lo advierte, pero no es una validación limpia |
