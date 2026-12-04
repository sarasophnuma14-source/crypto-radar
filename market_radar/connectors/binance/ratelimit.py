"""Limitador de peso para REST (ventana deslizante de 1 minuto) con sincronización con el servidor.

El peso que calcula el cliente es una estimación para presupuestar; la contabilidad autoritativa es la cabecera
X-MBX-USED-WEIGHT-1M del servidor, que se incorpora tras cada respuesta.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Deque, Optional, Tuple

from .errors import IpBannedError

WINDOW_S = 60.0


class WeightLimiter:
    def __init__(self, limit_per_min: int = 2400, budget_fraction: float = 0.6,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.budget = int(limit_per_min * budget_fraction)
        if self.budget < 1:
            raise ValueError("presupuesto de peso inválido")
        self._clock, self._sleep = clock, sleep
        self._events: Deque[Tuple[float, int]] = deque()
        self._server: Optional[Tuple[float, int]] = None
        self._cooldown_until = 0.0
        self._banned_until = 0.0
        self._lock = threading.Lock()
        self.waited_s = 0.0

    def _purge(self, now: float) -> None:
        while self._events and now - self._events[0][0] >= WINDOW_S:
            self._events.popleft()

    def _effective_used(self, now: float) -> int:
        local = sum(w for _, w in self._events)
        if self._server and now - self._server[0] < WINDOW_S:
            return max(local, self._server[1])
        return local

    def _wait_needed(self, weight: int, now: float) -> float:
        if now < self._banned_until:
            raise IpBannedError(self._banned_until - now)
        wait = max(0.0, self._cooldown_until - now)
        if self._effective_used(now) + weight > self.budget:
            free = 0
            need = self._effective_used(now) + weight - self.budget
            expiry = 0.0
            for t, w in self._events:
                free += w
                expiry = t + WINDOW_S - now
                if free >= need:
                    break
            if self._server and now - self._server[0] < WINDOW_S:
                expiry = max(expiry, self._server[0] + WINDOW_S - now)
            wait = max(wait, expiry)
        return wait

    def acquire(self, weight: int) -> None:
        if weight > self.budget:
            raise ValueError(f"peso {weight} excede el presupuesto {self.budget}")
        while True:
            with self._lock:
                now = self._clock()
                self._purge(now)
                wait = self._wait_needed(weight, now)
                if wait <= 0:
                    self._events.append((now, weight))
                    return
            self.waited_s += wait
            self._sleep(wait)

    def observe_server_weight(self, used_1m: int) -> None:
        with self._lock:
            self._server = (self._clock(), used_1m)

    def cooldown(self, seconds: float) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, self._clock() + seconds)

    def ban(self, seconds: float) -> None:
        with self._lock:
            self._banned_until = max(self._banned_until, self._clock() + seconds)

    def used(self) -> int:
        with self._lock:
            now = self._clock()
            self._purge(now)
            return self._effective_used(now)
