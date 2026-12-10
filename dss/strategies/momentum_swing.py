"""旧 SwingOrchestrator 的平台策略门面（shadow 迁移用）。

实际选股/复核仍由旧编排器完成；本类只把预计算好的 legacy 结果转成
Signal/StrategyReview，不直接访问数据源或下单。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from dss.domain.legacy_swing import reviews_from_legacy, signals_from_legacy
from dss.domain.models import (
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)


class MomentumSwingStrategy:
    metadata = StrategyMetadata(
        strategy_id="momentum-swing-legacy",
        name="旧短线编排器桥接",
        horizon=Horizon.SHORT_1_10D,
        universe_policy={"source": "legacy_swing"},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005},
        capital_weight=0.60,
        max_hold_days=10,
        benchmark="000300.SH",
        version="0.1.0",
    )

    def __init__(self, legacy_result: Optional[Dict[str, Any]] = None):
        self.legacy_result: Dict[str, Any] = legacy_result or {}
        self._signals: List[Signal] = []
        self._reviews: List[StrategyReview] = []
        self.set_legacy_result(self.legacy_result)

    def set_legacy_result(self, result: Dict[str, Any], as_of: str = "") -> None:
        self.legacy_result = result or {}
        self._signals = signals_from_legacy(
            self.legacy_result, as_of=as_of,
            strategy_id=self.metadata.strategy_id, sleeve_id="swing-legacy",
        )
        self._reviews = reviews_from_legacy(
            self.legacy_result, as_of=as_of, strategy_id=self.metadata.strategy_id,
        )

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        return [s.ts_code for s in self._signals]

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        return list(self._signals)

    def review_position(self, position: Position, snapshot: MarketSnapshot) -> StrategyReview:
        for review in self._reviews:
            if review.ts_code == position.ts_code:
                return review
        return StrategyReview(
            strategy_id=self.metadata.strategy_id,
            ts_code=position.ts_code,
            as_of=snapshot.as_of,
            action=SignalAction.HOLD,
            reason="LEGACY_HOLD",
        )

    def plan_exit(self, position: Position, snapshot: MarketSnapshot) -> Optional[Dict[str, Any]]:
        review = self.review_position(position, snapshot)
        if review.action == SignalAction.HOLD:
            return None
        return {"action": review.action.value, "reason": review.reason, "exit_price": review.exit_price}
