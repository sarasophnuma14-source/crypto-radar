# EMA20 Retest Indicator Agent

## Scope and safety
This agent is a **read-only signal and alert service**. It reuses `market_radar.strategies.ema20_retest.Ema20RetestStrategy` and the existing closed-candle feed. It does not import an exchange execution adapter, risk order manager, or order endpoint. It never submits, amends, or cancels orders. It does not change the execution guard or `ALGO_RECONCILIATION_VALIDATED`.

The TradingView script is a visual port for chart use. The Python engine remains the source of truth for Crypto Radar alerts. Both use 3m candles, EMA20, ATR14, three prior closes on the opposite side, a 10-candle retest window, maximum penetration 0.5 ATR, EMA slope lookback 5, minimum slope 0.00005 per bar, SL buffer 0.25 ATR and 2R target.

## Files
- `tradingview/ema20_retest_indicator.pine`: Pine Script v6 overlay, plots EMA20 and confirmed LONG/SHORT labels; emits dynamic JSON alerts.
- `market_radar/alerts/indicator.py`: computes alert levels, persists dedupe claims in AuditStore and optionally sends Telegram.
- `market_radar/tests/test_indicator_alerts.py`: unit tests for 2R math, dedupe, invalid stop placement and SHORT direction.

## Telegram
Set environment variables on the host (never paste tokens into source control or chat):
- `EMA20_ALERT_TELEGRAM_BOT_TOKEN`
- `EMA20_ALERT_TELEGRAM_CHAT_ID`

Create a notifier with `telegram_notifier()` and pass it to `IndicatorAlertService(store, notifier)`. The service raises if credentials are absent; alert generation itself can run without Telegram by leaving notifier unset.

## TradingView
1. Open TradingView Pine Editor and paste `tradingview/ema20_retest_indicator.pine`.
2. Add the script to a Binance USDⓈ-M perpetual chart on 3m.
3. Create an alert with condition **Any alert() function call**.
4. Use webhook URL only if you operate your own authenticated receiver; do not put API keys in the alert message.

## Important parity note
TradingView's historical next-bar execution proxy uses the next bar open. The Crypto Radar Python alert service expects the caller to provide the next available bid/ask reference from the public book ticker. On a live chart, the script alert fires on the first tick of the next bar. Slippage and spread can therefore make reference prices differ. No claim of exact cross-platform fill equivalence is made.

## Limitations
This change adds the reusable alert service and chart indicator, not a new autonomous daemon or public webhook receiver. Integrate `IndicatorAlertService.publish(signal, entry_reference)` into a read-only runtime consumer of `CandleFeed` to run continuously. This separation avoids duplicating the existing market-data lifecycle or accidentally coupling alerts to order execution.
