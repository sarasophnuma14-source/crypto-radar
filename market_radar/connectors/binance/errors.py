"""Errores del conector Binance (solo lectura)."""
from __future__ import annotations

from typing import Optional


class ConnectorError(Exception):
    pass


class ForbiddenEndpoint(ConnectorError):
    """El cliente solo permite una lista cerrada de endpoints públicos de lectura."""


class TransportError(ConnectorError):
    """Fallo de red / timeout (reintentable)."""


class TransientServerError(ConnectorError):
    """HTTP 5xx tras agotar reintentos."""

    def __init__(self, status: int, msg: str = ""):
        super().__init__(f"HTTP {status} {msg}".strip())
        self.status = status


class RateLimitError(ConnectorError):
    """HTTP 429: se excedió el límite de peso. No se reintenta; el limitador entra en enfriamiento."""

    def __init__(self, retry_after_s: Optional[float]):
        super().__init__(f"429 rate limited, retry_after={retry_after_s}")
        self.retry_after_s = retry_after_s


class IpBannedError(ConnectorError):
    """HTTP 418: IP bloqueada temporalmente por seguir enviando tras 429."""

    def __init__(self, retry_after_s: Optional[float]):
        super().__init__(f"418 IP banned, retry_after={retry_after_s}")
        self.retry_after_s = retry_after_s


class GeoRestrictedError(ConnectorError):
    """HTTP 451: región o jurisdicción no permitida. No hay reintento ni rodeo."""


class BinanceAPIError(ConnectorError):
    def __init__(self, status: int, code: Optional[int], msg: str):
        super().__init__(f"HTTP {status} code={code} msg={msg}")
        self.status, self.code, self.msg = status, code, msg


class StreamError(ConnectorError):
    pass


class OrderBookDesync(StreamError):
    """El libro local perdió la secuencia y debe reinicializarse desde un snapshot."""
