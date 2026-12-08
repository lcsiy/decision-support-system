from __future__ import annotations

from typing import Any, Dict, List, Protocol, runtime_checkable

from dss.domain.models import (
    MarketSnapshot,
    Position,
    Signal,
    StrategyMetadata,
    StrategyReview,
)


@runtime_checkable
class Strategy(Protocol):
    metadata: StrategyMetadata

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        ...

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        ...

    def review_position(self, position: Position, snapshot: MarketSnapshot) -> StrategyReview:
        ...

    def plan_exit(self, position: Position, snapshot: MarketSnapshot) -> Dict[str, Any] | None:
        ...


@runtime_checkable
class StrategyRepository(Protocol):
    def get(self, strategy_id: str) -> Strategy:
        ...

    def all(self) -> List[Strategy]:
        ...

    def enabled(self) -> List[Strategy]:
        ...
