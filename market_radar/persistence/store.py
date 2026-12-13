"""Persistencia SQLite (stdlib): registro de auditoría append-only + estado de señales/operaciones.

- `events` es solo-anexado (triggers impiden UPDATE/DELETE): cada cambio de estado puede reconstruirse.
- `signals.signal_id` es PRIMARY KEY: `claim_signal` es atómico y evita entradas duplicadas tras reconexión/reinicio.
- Los payloads se redactan (claves, firmas) antes de escribirse.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from enum import Enum
from typing import Any, Dict, List, Optional

from ..logging_utils import redact


class SignalStatus(str, Enum):
    CLAIMED = "CLAIMED"          # reserva idempotente de señal
    ALERTED = "ALERTED"          # señal informativa publicada; no implica ejecución
    REJECTED = "REJECTED"        # rechazada por riesgo/validación
    ENTRY_SENT = "ENTRY_SENT"
    ENTRY_UNRESOLVED = "ENTRY_UNRESOLVED"   # resultado ambiguo (timeout/inconsistencia): se mantiene la reserva y se bloquea el símbolo
    OPEN = "OPEN"                # entrada llena y protegida (SL+TP)
    CLOSED = "CLOSED"
    FAILED = "FAILED"


SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL, type TEXT NOT NULL, symbol TEXT, direction TEXT,
  signal_id TEXT, order_id TEXT, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_signal ON events(signal_id);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'events is append-only'); END;
CREATE TABLE IF NOT EXISTS signals(
  signal_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, direction TEXT NOT NULL, status TEXT NOT NULL,
  created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL, plan TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


class AuditStore:
    def __init__(self, path: str = ":memory:", clock_ms=lambda: int(time.time() * 1000)):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._clock = clock_ms

    # ---- auditoría ----
    def append(self, type_: str, *, symbol: Optional[str] = None, direction: Optional[str] = None,
               signal_id: Optional[str] = None, order_id: Optional[str] = None, **payload: Any) -> int:
        body = json.dumps(redact(payload), default=str, sort_keys=True)
        with self._lock:
            cur = self._db.execute("INSERT INTO events(ts_ms,type,symbol,direction,signal_id,order_id,payload) VALUES(?,?,?,?,?,?,?)",
                                   (self._clock(), type_, symbol, direction, signal_id, order_id, body))
            return int(cur.lastrowid)

    def events(self, signal_id: Optional[str] = None) -> List[Dict[str, Any]]:
        q, a = "SELECT seq,ts_ms,type,symbol,direction,signal_id,order_id,payload FROM events", ()
        if signal_id:
            q, a = q + " WHERE signal_id=?", (signal_id,)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY seq", a).fetchall()
        return [dict(seq=r[0], ts_ms=r[1], type=r[2], symbol=r[3], direction=r[4], signal_id=r[5], order_id=r[6],
                     payload=json.loads(r[7])) for r in rows]

    def reconstruct(self, signal_id: str) -> List[str]:
        """Secuencia de tipos de evento de una señal (reconstrucción de su ciclo de vida)."""
        return [e["type"] for e in self.events(signal_id)]

    # ---- señales ----
    def claim_signal(self, signal_id: str, symbol: str, direction: str) -> bool:
        """True solo la primera vez que se ve este id (atómico). Evita duplicados tras reconexión/reinicio."""
        now = self._clock()
        with self._lock:
            cur = self._db.execute("INSERT OR IGNORE INTO signals(signal_id,symbol,direction,status,created_ms,updated_ms) "
                                   "VALUES(?,?,?,?,?,?)", (signal_id, symbol, direction, SignalStatus.CLAIMED.value, now, now))
            return cur.rowcount == 1

    def set_status(self, signal_id: str, status: SignalStatus, plan: Optional[dict] = None, result: Optional[dict] = None) -> None:
        with self._lock:
            self._db.execute("UPDATE signals SET status=?, updated_ms=?, plan=COALESCE(?,plan), result=COALESCE(?,result) WHERE signal_id=?",
                             (status.value, self._clock(), None if plan is None else json.dumps(plan, default=str),
                              None if result is None else json.dumps(result, default=str), signal_id))

    def get_signal(self, signal_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._db.execute("SELECT signal_id,symbol,direction,status,plan,result FROM signals WHERE signal_id=?",
                                 (signal_id,)).fetchone()
        if not r:
            return None
        return {"signal_id": r[0], "symbol": r[1], "direction": r[2], "status": SignalStatus(r[3]),
                "plan": json.loads(r[4]) if r[4] else None, "result": json.loads(r[5]) if r[5] else None}

    def signals_with_status(self, *statuses: SignalStatus) -> List[Dict[str, Any]]:
        qs = ",".join("?" * len(statuses))
        with self._lock:
            ids = [r[0] for r in self._db.execute(f"SELECT signal_id FROM signals WHERE status IN ({qs}) ORDER BY created_ms",
                                                   [s.value for s in statuses])]
        return [self.get_signal(i) for i in ids]

    # ---- kv (estado de riesgo, etc.) ----
    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, json.dumps(value)))

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            r = self._db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def raise_alert(self, key: str, message: str, now_ms: int) -> None:
        """Alerta persistente: sobrevive a reinicios y solo se limpia al resolver la causa."""
        alerts = self.get("alerts", {}) or {}
        alerts[key] = {"message": message, "since_ms": alerts.get(key, {}).get("since_ms", now_ms)}
        self.put("alerts", alerts)
        self.append("ALERT_RAISED", signal_id=key if ":" in key else None, reason=message)

    def clear_alert(self, key: str) -> None:
        alerts = self.get("alerts", {}) or {}
        if alerts.pop(key, None) is not None:
            self.put("alerts", alerts)
            self.append("ALERT_CLEARED", signal_id=key if ":" in key else None)

    def active_alerts(self) -> dict:
        return dict(self.get("alerts", {}) or {})

    def close(self) -> None:
        self._db.close()
