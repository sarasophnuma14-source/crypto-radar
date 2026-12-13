# EMA20 Retest — especificación formal (Fase B)

Mercado: Binance USDⓈ-M Futures, perpetuos USDT en `TRADING`. Velas de 3 m. Todos los umbrales son
**parámetros configurables** (`strategies/ema20_retest.py::Ema20Params`) y **ninguno está optimizado**: son valores
iniciales razonables, no calibrados con datos. Prohibido ajustarlos con el tramo de test fuera de muestra.

## Entradas / causalidad
Solo velas **cerradas**, en orden estricto y contiguas (`open_time[t] = open_time[t-1] + 180 000 ms`).
EMA20 = SMA(20) como semilla + recursión `alpha = 2/21`; ATR = Wilder(14). El valor en `t` solo usa datos `<= t`.

## Máquina de estados por símbolo
`IDLE → WAITING_RETEST_LONG | WAITING_RETEST_SHORT → (CONFIRMED | INVALIDATED | EXPIRED) → IDLE`
Un único estado de espera por símbolo (no hay entradas múltiples por ruptura: tras `CONFIRMED` el estado vuelve a `IDLE` y
la siguiente ruptura exige un nuevo cruce).

### Ruptura LONG (vela `b`)
`close[b] > ema[b]` y las `prior_bars_opposite` (3) velas anteriores cerraron `< ema` (el precio "venía debajo").
SHORT: simétrico. Se registra `breakout_price = close[b]` y se activa la espera.

### Vela de retesteo LONG (velas `b+1 … b+max_wait_candles`, 10)
Por cada vela posterior, por este orden:
1. `close <= ema` → **INVALIDADA** (cierre al lado contrario antes de confirmar).
2. Si `k > max_wait_candles` → **EXPIRADA** (se evalúa antes que la confirmación; la vela nº 11 ya no confirma).
3. Confirmación si todas se cumplen: `low <= ema` (toca/atraviesa), `ema - low <= max_penetration_atr * ATR`
   (atraviesa "ligeramente"), `close > ema`, `close > open` (rechazo alcista) y pendiente suficiente:
   `(ema[t] - ema[t-slope_lookback]) / ema[t] / slope_lookback >= min_slope_per_bar` (LONG; SHORT con signo contrario).
   Una vela que no cumple todo deja la espera abierta hasta expirar.
SHORT: lógica inversa (`high >= ema`, `high - ema <= pen*ATR`, `close < ema`, `close < open`).

### Señal y entrada
En la confirmación se emite una `Signal` con id determinista `"{symbol}:{LONG|SHORT}:{open_time_ruptura}"`:
mismo id tras reconexión/reinicio ⇒ el almacén la rechaza como duplicada. La entrada se ejecuta en **el siguiente precio
disponible** (mercado, nunca al cierre de la vela confirmadora; en backtest: apertura de la vela siguiente).
`stop = extremo del retesteo ∓ sl_atr_buffer * ATR`; `TP = entrada_efectiva ± rr * |entrada_efectiva − stop|` (rr = 2).
El stop nunca se amplía tras entrar.

## Filtros de datos (bloquean señales, no estado)
- Vela incompleta → ignorada. Duplicada/antigua → ignorada. Hueco → estado de espera descartado y el motor exige
  recalentamiento (`DATA_GAP`).
- Señal obsoleta: `now - close_time > max_signal_age_ms` → se suprime (`STALE`).
- Historial insuficiente (`< min_candles`) → sin señal.
