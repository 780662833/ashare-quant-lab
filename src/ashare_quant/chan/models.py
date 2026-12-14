"""Typed, deterministic records for CZSC scanner outputs."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

class BuyPoint(StrEnum):
    FIRST = "1buy"
    SECOND = "2buy"
    THIRD = "3buy"

class SignalLifecycle(StrEnum):
    ACTIVE = "ACTIVE"
    CONFIRMED = "CONFIRMED"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    SUPERSEDED = "SUPERSEDED"

@dataclass(frozen=True, slots=True)
class ChanSignal:
    """A confirmed, versioned buy-point signal with source provenance."""
    signal_id: str
    instrument: str
    buy_point: BuyPoint
    timeframe: str
    signal_date: str
    confirmation_date: str
    rule_version: str
    czsc_version: str
    source_revisions: tuple[tuple[str, str], ...]
    structure_refs: tuple[str, ...]
    score: float
    score_components: tuple[tuple[str, float], ...]
    lifecycle: SignalLifecycle = SignalLifecycle.CONFIRMED

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation with stable field names."""
        value = asdict(self)
        value["buy_point"] = self.buy_point.value
        value["lifecycle"] = self.lifecycle.value
        value["source_revisions"] = dict(self.source_revisions)
        value["score_components"] = dict(self.score_components)
        return value
