# CHANGELOG

## 2.1.0 — 2026-12-14 (rama `claude/correo-renovacion-legal`)

### Cuentas y correo
- `radar/mailer.py`: envío por la API de Resend o por SMTP. Los enlaces se arman solo con `PUBLIC_URL`, nunca con la
  cabecera Host, para que nadie pueda robar un enlace de recuperación. Sin configuración, todo sigue como antes.
- Confirmación de correo con enlace de un solo uso (48 h) y botón para reenviarlo (máx. 3 por hora).
- Recuperación de contraseña con enlace de un solo uso (1 h): misma respuesta exista o no la cuenta, límites por
  conexión y por correo, desbloquea la cuenta y cierra todas las sesiones al cambiarla.
- Con correo configurado, el administrador recibe sus permisos solo después de confirmar el correo.
- Para pagar un plan hay que tener el correo confirmado (cuando el correo está configurado).
- Base de datos: tabla `email_tokens` (solo el SHA-256 de cada enlace) y columnas `email_verified` y `plan_notice`,
  que se agregan solas a bases ya creadas.

### Pagos
- Comprobante por correo al confirmarse un pago (aclara que no es factura electrónica).
- Avisos de renovación 7 días y 1 día antes de vencer y el día que vence, una sola vez por vencimiento.

### Legal
- Borradores sin publicar en `docs/legal/`: términos y condiciones, política de datos y lista de lo que falta revisar.

### Pruebas
- 21 pruebas nuevas (T18): verificación, recuperación, enlace con Host falso, enlaces vencidos o reusados,
  límites, admin, pago con correo sin confirmar, comprobante, avisos, migración de una base vieja, Resend y SMTP.

## 2.0.0 — 2026-11-15 (rama `claude/project-thread-i8udp5`)

Respaldo de la versión anterior: rama `main` (commit 34f6898) y etiqueta local `backup-pre-2.0`.

### Fase A · Auditoría
- `AUDIT_REPORT.md`: 40 hallazgos (7 críticos, 13 altos, 14 medios, 6 bajos) con archivo, línea, evidencia y solución.

### Fase B · Correcciones críticas
- Backtest simple: entra a la apertura siguiente (antes compraba al mismo cierre de la señal).
- Backtest de cartera: exposición con órdenes pendientes, stop el día del llenado, valoración al último cierre.
- Señales solo con velas cerradas. Escrituras atómicas y alertas sin duplicados entre hilos.
- Seguridad: CSRF, límite de intentos, cuerpo máximo de 64 KB, cabeceras CSP/nosniff/frame, números finitos.

### Fases C a F · Motor cuantitativo nuevo (`radar/quant`)
- Calidad de datos, indicadores causales, Early Entry Detector por 7 familias sin indicadores repetidos.
- Detector de manipulación con evidencias, Exit Intelligence de 4 decisiones, régimen de 5 estados y plan de operación.

### Fase G · Backtest profesional
- `radar/quant/backtest_pro.py`: universo por fecha (sin elegir las ganadoras de hoy), órdenes límite y stop-buy reales,
  costes, stops pesimistas, parciales, freno por drawdown con pausa, monedas retiradas.
- `research/backtest_pro_run.py`: diseño y fuera de muestra, calibración, walk-forward anual, sensibilidad y validación del puntaje.
- Resultado honesto en `BACKTEST_REPORT.md`: **no supera la validación fuera de muestra**.

### Fase H · Memecoins
- `radar/meme_radar.py`: antigüedad, liquidez, volumen relativo, FDV, perfil de riesgo; on-chain N/D.

### Fase I · Smart Portfolio
- `radar/quant/portfolio.py`: tamaño por riesgo y límites por activo, categoría, correlación, riesgo abierto y drawdown.

### Fases J y K · Escáner y Telegram
- Escáner con el motor nuevo, descargas en paralelo y libro de órdenes. Ranking que prioriza fases tempranas.
- Alertas por transición (PRE-EXPLOSION, ruptura, zona de entrada, riesgo, distribución, salida, régimen) y resúmenes diario y semanal.

### Fase L · SaaS
- Cuentas, sesiones, CSRF, bloqueo de intentos, registro de actividad, planes Libre / Pro / Élite.
- Pagos con Wompi y NOWPayments: el plan solo se concede tras verificar la firma y reconsultar la transacción en la API.
- PostgreSQL en producción, SQLite en local. Bot de Telegram por usuario.

### Fase M · Interfaz
- Panel de 11 secciones: Dashboard, Oportunidades tempranas, Mercado, Rupturas, Memecoins, Salidas, Cartera,
  Backtesting, Rendimiento, Alertas, Configuración. Inicio de sesión, planes y administración. Solo datos del backend.

### Fase N · Pruebas
- `tests/test_suite.py`: 158 pruebas ejecutadas y aprobadas (`TEST_REPORT.md`). Encontraron y se corrigieron 3 fallos reales: IP falsificable en los límites por IP,
  texto como bytes en PostgreSQL SQL_ASCII y datos desactualizados marcados como válidos.

### Fase O · Documentación
- `docs/INSTALACION_Y_DESPLIEGUE.md`, `docs/ARQUITECTURA.md`, `PENDIENTES.md`, este archivo.
- `render.yaml` con las variables del modo SaaS y `requirements.txt` (psycopg).
- Web de ventas: la tarjeta del motor principal muestra el resultado fuera de muestra de la 2.0.

## Comparativa: versión original frente a 2.0

| Aspecto | Original (34f6898) | 2.0 |
| --- | --- | --- |
| Backtest | Compraba al cierre que generaba la señal; 26 monedas elegidas hoy | Orden desde la apertura siguiente; universo de 150 por fecha entre 661 pares; costes y stops pesimistas |
| Validación | Ninguna separación | Diseño / fuera de muestra, walk-forward, sensibilidad, validación del puntaje |
| Resultado medido | No comparable (sesgado) | +25,8 % en 6,3 años; −18,6 % fuera de muestra. Ventaja no demostrada |
| Velas | Usaba la vela del día aún abierta | Solo velas cerradas y control de calidad de datos |
| Puntaje | Indicadores contados varias veces | Cada indicador en una sola familia, con evidencias |
| Manipulación | Una regla de falsa ruptura | Detector con evidencias y libro de órdenes |
| Salidas | Una condición débil cerraba todo | 4 decisiones, al menos 2 familias para cerrar |
| Régimen | 5 estados, sin volatilidad | 5 estados con alta volatilidad y capitulación; ajusta tamaño, umbral y fases |
| Cartera | Riesgo por operación y % por activo | Límites por categoría, correlación, riesgo abierto, liquidez y drawdown |
| Usuarios | Una contraseña compartida | Cuentas individuales, sesiones seguras, planes, datos aislados |
| Pagos | Página de ventas sin cobro | Wompi y NOWPayments verificados con firma y API |
| Persistencia en Render | Se borraba en cada reinicio | PostgreSQL |
| Telegram | Un chat fijo | Cada usuario vincula su chat; comandos y resúmenes |
| Panel | Vistas originales | 11 secciones con datos reales |
| Pruebas | Scripts de humo | 158 pruebas automáticas |

## Day Trader (pestaña nueva, rama feature/daytrader-tab)
- Pestaña "Day Trader": escáner en vivo de rupturas del rango de apertura (ORB) en ~50 acciones líquidas de EE. UU., cada 5 min en horario de mercado (lun–vie 9:45–15:30 ET). Envía las señales nuevas por Telegram (si está configurado) y las muestra en el panel.
- Solo informativo: sin broker ni órdenes. Se desactiva con `DAYTRADER=0`; lista propia con `DAYTRADER_SYMBOLS`.
- Escáner vendorizado de https://github.com/Jakeschincariol/day-trader-skill (MIT) en `radar/vendor_daytrader/`.

## Agentes IA (pestaña nueva, rama feature/agentes-ia-tab)
- Pestaña "Agentes IA": precio y velas en vivo (se refresca cada 10 s) de oro (PAXG), Bitcoin, Ethereum, Solana y XRP en 5 m, 15 m y 1 h, con cinco agentes de reglas (tendencia, momentum, MACD, volatilidad y zonas) que votan alcista, bajista o neutral.
- Solo análisis sobre velas reales: sin operaciones, ganancias ni saldos simulados.

## Day Trader: skills completas (rama feature/daytrader-11-skills)
- Se vendorizan las skills de análisis del fork sarasophnuma14-source/day-trader-skill (MIT) en `radar/vendor_daytrader/` (commit en VENDOR.md): escáner, noticias, entrada, salida, simulación, tamaño, riesgo, analista y Congreso. `trader-broker` NO se incluye: la app nunca envía órdenes.
- Pestaña Day Trader: botón "Analizar" por señal o ticker que encadena noticias → entrada → stop/objetivo → simulación → tamaño → riesgo → resultados trimestrales (se detiene si la entrada aún no se activó). Tarjeta "Congreso de EE. UU.".
- Variables opcionales: `SEC_USER_AGENT` ("Tu Nombre tu@correo.com", la SEC lo pide), `DAYTRADER_BUDGET`, `DAYTRADER_MAX_LOSS`, `DAYTRADER_REPLAYS`.
