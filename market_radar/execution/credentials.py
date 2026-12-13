"""Credenciales SOLO de Testnet. Las variables de producción (BINANCE_API_KEY/SECRET) no se leen en ningún punto."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping, Optional

ENV_TESTNET_KEY = "BINANCE_TESTNET_API_KEY"
ENV_TESTNET_SECRET = "BINANCE_TESTNET_API_SECRET"


class CredentialsMissing(RuntimeError):
    pass


@dataclass(frozen=True)
class TestnetCredentials:
    __test__ = False  # no es un caso de prueba para pytest
    api_key: str = field(repr=False)
    api_secret: str = field(repr=False)

    def __repr__(self) -> str:
        return "TestnetCredentials(***)"

    __str__ = __repr__


def load_testnet_credentials(env: Optional[Mapping[str, str]] = None) -> TestnetCredentials:
    env = os.environ if env is None else env
    k, s = (env.get(ENV_TESTNET_KEY) or "").strip(), (env.get(ENV_TESTNET_SECRET) or "").strip()
    if not k or not s:
        raise CredentialsMissing(f"Faltan {ENV_TESTNET_KEY} / {ENV_TESTNET_SECRET}. Sin credenciales no se envían órdenes.")
    return TestnetCredentials(k, s)
