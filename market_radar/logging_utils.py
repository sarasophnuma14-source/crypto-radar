"""Logs estructurados (JSON por línea) con redacción de credenciales."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

_SENSITIVE_KEYS = re.compile(r"(api[-_]?key|secret|signature|token|password|listenkey|authorization)", re.I)
_SENSITIVE_VALUE = re.compile(r"((?:api[-_]?key|secret|signature|token|password|listenkey)=)[^&\s\"']+", re.I)
REDACTED = "***REDACTED***"


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: (REDACTED if _SENSITIVE_KEYS.search(str(k)) else redact(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return _SENSITIVE_VALUE.sub(lambda m: m.group(1) + REDACTED, obj)
    return obj


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": round(time.time(), 3), "level": record.levelname, "logger": record.name,
                   "event": redact(record.getMessage())}
        extra = getattr(record, "fields", None)
        if extra:
            payload.update(redact(extra))
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def get_logger(name: str, level: str = "INFO") -> logging.Logger:
    log = logging.getLogger(f"market_radar.{name}")
    if not any(isinstance(h.formatter, JsonFormatter) for h in log.handlers):
        h = logging.StreamHandler()
        h.setFormatter(JsonFormatter())
        log.addHandler(h)
        log.propagate = False
    log.setLevel(level)
    return log


def log_event(log: logging.Logger, level: int, event: str, **fields: Any) -> None:
    log.log(level, event, extra={"fields": fields})
