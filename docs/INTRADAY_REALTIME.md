# Radar intradía y alertas Telegram

## Qué hace
- Escanea una cesta limitada (hasta 8 símbolos: ranking, BTC/ETH y watchlist) cada 15 segundos.
- Lee velas cerradas de 1m, 3m, 5m y 15m desde los adaptadores públicos de Binance/Bybit/OKX.
- Exige dirección alineada en las cuatro temporalidades; calcula un score técnico heurístico con EMA 9/20/50, RSI, MACD, volumen relativo y ubicación del cierre.
- Publica el feed en `GET /api/intraday` y lo muestra en el dashboard.
- Envía alertas `INTRADAY LONG` / `INTRADAY SHORT` a través del sistema de alertas Telegram ya existente. Dedupe por tipo y símbolo durante 30 minutos.

## Telegram
En modo de usuario único, configura `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` como variables de entorno o en Configuración → Alertas del panel. Usa el botón «Enviar mensaje de prueba». No compartas el token en chats ni lo subas al repositorio.

En modo cuentas, el envío masivo usa el bot global `TELEGRAM_BOT_TOKEN` y los chats vinculados, sujeto a las reglas de planes existentes.

## Límites y honestidad operativa
- Es polling REST cada 15 segundos, no un stream WebSocket tick-a-tick.
- Las señales solo se confirman al cierre de vela 1m; las velas abiertas no disparan señales.
- El score no es una probabilidad calibrada ni garantiza rentabilidad.
- No coloca órdenes ni requiere claves privadas. Solo consulta endpoints públicos.
- El escáner de baja latencia analiza una cesta acotada para moderar consumo y límites de API.
- El servicio debe estar desplegado y en ejecución para que el planificador envíe alertas; el código en una rama GitHub por sí solo no ejecuta procesos.
