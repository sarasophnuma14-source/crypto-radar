"""Registro dinámico de instrumentos: detecta altas, bajas y cambios de reglas del contrato."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List

from ..domain.models import Instrument


@dataclass(frozen=True)
class InstrumentChange:
    symbol: str
    kind: str  # ADDED | REMOVED | RULES_CHANGED


class InstrumentRegistry:
    def __init__(self) -> None:
        self._by_symbol: Dict[str, Instrument] = {}

    def update(self, instruments: Iterable[Instrument]) -> List[InstrumentChange]:
        new = {i.symbol: i for i in instruments}
        changes = [InstrumentChange(s, "ADDED") for s in new if s not in self._by_symbol]
        changes += [InstrumentChange(s, "RULES_CHANGED") for s, i in new.items()
                    if s in self._by_symbol and self._by_symbol[s].rules_signature() != i.rules_signature()]
        changes += [InstrumentChange(s, "REMOVED") for s in self._by_symbol if s not in new]
        self._by_symbol = new
        return changes

    def get(self, symbol: str):
        return self._by_symbol.get(symbol)

    def all(self) -> List[Instrument]:
        return list(self._by_symbol.values())

    def eligible(self) -> List[Instrument]:
        return sorted((i for i in self._by_symbol.values() if i.eligible), key=lambda i: i.symbol)
