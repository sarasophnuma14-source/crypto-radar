# Preview del sistema de señales

## Ejecutar en local

1. Actualiza la rama `feature/probability-levels-radar`.
2. Instala los requisitos existentes: `python3 -m pip install -r requirements.txt`.
3. Inicia el servidor: `python3 main.py serve`.
4. Abre `http://127.0.0.1:8777/static/signals-preview.html`.

La página consulta velas públicas de Binance USDⓈ-M Futures desde el navegador. No necesita API key, base de datos adicional ni servicio de pago. Si Binance no responde o bloquea la petición, la interfaz muestra el error; no inventa datos.

## Alcance de esta preview

- Símbolos iniciales: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT y DOGEUSDT.
- Temporalidades: 5m, 15m, 1h y 4h.
- Solo velas cerradas.
- Scores UP/DOWN/NEUTRAL, evidencias, EMA, RSI, ATR, soportes/resistencias y niveles referenciales.
- Estados de señal y registro local del navegador.
- Refresco periódico y manual.

## Seguridad y límites

**Sistema de señales. No ejecuta operaciones.** Solo utiliza endpoints públicos de consulta. No solicita credenciales privadas, no contiene rutas ni adaptadores de órdenes y no conecta a brokers para ejecutar. Los niveles de entrada, invalidación y objetivos son referencias analíticas. Los scores son experimentales y no probabilidades calibradas.

El historial de esta primera preview queda en el almacenamiento local del navegador; no es todavía un historial multiusuario sincronizado. La validación de resultados es básica y no sustituye un backtest walk-forward.

## Preview publicada

URL: https://crypto-radar-signals-preview.vercel.app

La preview está publicada como un proyecto Vercel separado (`crypto-radar-signals-preview`), sin conectar ni modificar el proyecto de producción de Crypto Radar. El despliegue confirmado por Vercel quedó en estado `READY`. Esta publicación es una instantánea estática del HTML de la rama; los próximos cambios de GitHub no se publican automáticamente y requieren un nuevo despliegue.
