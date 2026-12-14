"""Persistent, deduplicated notifications for EMA20 Retest signals.

This module has no exchange adapter and cannot create, modify or cancel orders.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Callable, Optional

from ..persistence.store import AuditStore, SignalStatus
from ..strategies.ema20_retest import Signal


@dataclass(frozen=True)
class IndicatorAlert:
    signal_id: str
    symbol: str
    direction: str
    confirmation_price: float
    entry_reference: float
    stop: float
    target: float
    risk_pct: float
    rr: float
    breakout_time_ms: int
    confirmation_time_ms: int
    status: str = "CONFIRMED"


class IndicatorAlertService:
    """Turns strategy signals into read-only alerts; SQLite claim prevents restart duplicates.

    Notification delivery is an at-least-once outbox: a failed notifier leaves a persisted
    CLAIMED record with its alert payload, which a later duplicate publish can retry.
    """

    def __init__(self, store: AuditStore, notifier: Optional[Callable[[IndicatorAlert], None]] = None,
                 rr: float = 2.0):
        if rr <= 0:
            raise ValueError("rr debe ser positivo")
        self.store, self.notifier, self.rr = store, notifier, rr

    def _deliver(self, alert: IndicatorAlert) -> IndicatorAlert:
        if self.notifier:
            try:
                self.notifier(alert)
            except Exception as exc:
                self.store.append("INDICATOR_NOTIFICATION_FAILED", symbol=alert.symbol,
                                  direction=alert.direction, signal_id=alert.signal_id,
                                  error_type=type(exc).__name__, mode="ALERT_ONLY")
                raise
        self.store.set_status(alert.signal_id, SignalStatus.ALERTED,
                              plan=asdict(alert),
                              result={"mode": "ALERT_ONLY", "orders_sent": False,
                                      "notification": "SENT" if self.notifier else "NOT_CONFIGURED"})
        self.store.append("INDICATOR_ALERT_PUBLISHED", symbol=alert.symbol,
                          direction=alert.direction, signal_id=alert.signal_id,
                          mode="ALERT_ONLY", orders_sent=False, alert=asdict(alert))
        return alert

    def retry_pending(self) -> int:
        """Reintenta alertas pendientes persistidas, incluso si la señal no vuelve a emitirse."""
        pending = self.store.signals_with_status(SignalStatus.CLAIMED)
        delivered = 0
        for record in pending:
            result = record.get("result") or {}
            plan = record.get("plan")
            if not plan or result.get("notification") != "PENDING":
                continue
            try:
                self._deliver(IndicatorAlert(**plan))
                delivered += 1
            except Exception:
                # El estado queda CLAIMED/PENDING; el siguiente ciclo volverá a intentarlo.
                continue
        return delivered

    def publish(self, signal: Signal, entry_reference: float) -> Optional[IndicatorAlert]:
        if entry_reference <= 0:
            raise ValueError("entry_reference debe ser positivo")
        claimed = self.store.claim_signal(signal.signal_id, signal.symbol, signal.direction)
        if not claimed:
            existing = self.store.get_signal(signal.signal_id)
            # Retry only a previously prepared notification. ALERTED/REJECTED records
            # remain terminal and are never sent again.
            if (existing and existing["status"] is SignalStatus.CLAIMED
                    and existing["plan"] and existing["result"]
                    and existing["result"].get("notification") == "PENDING"):
                return self._deliver(IndicatorAlert(**existing["plan"]))
            self.store.append("INDICATOR_ALERT_DUPLICATE", symbol=signal.symbol,
                              direction=signal.direction, signal_id=signal.signal_id)
            return None

        risk = (entry_reference - signal.stop_price if signal.direction == "LONG"
                else signal.stop_price - entry_reference)
        if risk <= 0:
            self.store.set_status(signal.signal_id, SignalStatus.REJECTED,
                result={"reason": "STOP_ON_WRONG_SIDE_OF_REFERENCE_PRICE"})
            self.store.append("INDICATOR_ALERT_REJECTED", symbol=signal.symbol,
                              direction=signal.direction, signal_id=signal.signal_id,
                              reason="STOP_ON_WRONG_SIDE_OF_REFERENCE_PRICE")
            return None
        target = entry_reference + self.rr * risk if signal.direction == "LONG" else entry_reference - self.rr * risk
        alert = IndicatorAlert(
            signal.signal_id, signal.symbol, signal.direction, signal.confirm_price,
            entry_reference, signal.stop_price, target, risk / entry_reference * 100,
            self.rr, signal.breakout_time_ms, signal.confirm_time_ms,
        )
        # Persist the complete alert before calling an external notifier. If Telegram
        # times out after accepting the message, a retry may duplicate it, but cannot lose it.
        self.store.set_status(signal.signal_id, SignalStatus.CLAIMED,
                              plan=asdict(alert),
                              result={"mode": "ALERT_ONLY", "orders_sent": False,
                                      "notification": "PENDING"})
        return self._deliver(alert)


def telegram_notifier(token: Optional[str] = None, chat_id: Optional[str] = None):
    """Build a Telegram sender. Credentials are read from env; never logged or persisted."""
    token = (token if token is not None else os.getenv("EMA20_ALERT_TELEGRAM_BOT_TOKEN", "")).strip()
    chat_id = (chat_id if chat_id is not None else os.getenv("EMA20_ALERT_TELEGRAM_CHAT_ID", "")).strip()
    if not token or not chat_id:
        raise ValueError("Configura EMA20_ALERT_TELEGRAM_BOT_TOKEN y EMA20_ALERT_TELEGRAM_CHAT_ID")
    def send(alert: IndicatorAlert) -> None:
        side = "🟢 LONG" if alert.direction == "LONG" else "🔴 SHORT"
        msg = (f"EMA20 RETEST · {side}\\n{alert.symbol} · 3m\\n"
               f"Confirmación: {alert.confirmation_price:.10g}\\nEntrada ref.: {alert.entry_reference:.10g}\\n"
               f"SL: {alert.stop:.10g}\\nTP (2R): {alert.target:.10g}\\n"
               f"Riesgo: {alert.risk_pct:.3f}% · ID: {alert.signal_id}\\n"
               "Solo alerta informativa. No se envió ninguna orden.")
        body = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
        with urllib.request.urlopen(req, timeout=15) as response:
            result = json.loads(response.read())
        if not result.get("ok"):
            raise RuntimeError("Telegram rechazó el envío de la alerta")
    return send
