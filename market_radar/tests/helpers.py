"""Utilidades de prueba: fixtures JSON y transporte HTTP simulado (sin red)."""
import json
from pathlib import Path
from typing import List, Union

from market_radar.connectors.binance.rest import TransportResponse
from market_radar.connectors.binance.errors import TransportError

FIX = Path(__file__).parent / "fixtures"


def fixture(name: str):
    return json.loads((FIX / name).read_text())


def ok(obj, headers=None) -> TransportResponse:
    return TransportResponse(200, headers or {}, json.dumps(obj).encode())


def err(status: int, body=None, headers=None) -> TransportResponse:
    return TransportResponse(status, headers or {}, json.dumps(body or {}).encode())


class FakeTransport:
    """Devuelve respuestas en orden; una excepción en la lista se lanza. Registra todas las URLs pedidas."""

    def __init__(self, responses: List[Union[TransportResponse, Exception]]):
        self.responses = list(responses)
        self.urls: List[str] = []

    def __call__(self, url: str, timeout: float):
        self.urls.append(url)
        if not self.responses:
            raise AssertionError(f"petición inesperada: {url}")
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t
        self.slept: List[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


__all__ = ["fixture", "ok", "err", "FakeTransport", "FakeClock", "TransportError"]
