from __future__ import annotations

from typing import List, Protocol, runtime_checkable

from dss.domain.models import Position, Trade


@runtime_checkable
class LedgerPort(Protocol):
    def record_fill(self, trade: Trade) -> None:
        ...

    def positions(self) -> List[Position]:
        ...

    def equity(self) -> float:
        ...
