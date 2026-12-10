"""旧 SwingOrchestrator 结果 → 平台对象适配器。

转换逻辑在 domain.legacy_swing；本适配器只负责调用旧编排器并做薄封装。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from dss.domain.legacy_swing import (
    LEGACY_SLEEVE_ID,
    LEGACY_STRATEGY_ID,
    reviews_from_legacy,
    signals_from_legacy,
)
from dss.domain.models import Horizon, Signal, StrategyMetadata, StrategyReview


@dataclass
class LegacySwingAdapter:
    strategy_id: str = LEGACY_STRATEGY_ID
    sleeve_id: str = LEGACY_SLEEVE_ID

    metadata = StrategyMetadata(
        strategy_id=LEGACY_STRATEGY_ID,
        name="旧短线编排器（桥接）",
        horizon=Horizon.SHORT_1_10D,
        universe_policy={"source": "legacy_swing"},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005},
        capital_weight=0.60,
        max_hold_days=10,
        benchmark="000300.SH",
        version="0.1.0",
    )

    def run_orchestrator(
        self,
        orchestrator: Any,
        trade_date: str | None = None,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        return orchestrator.run_daily(trade_date=trade_date, dry_run=dry_run)

    def to_signals(self, legacy_result: Dict[str, Any], as_of: str = "") -> List[Signal]:
        return signals_from_legacy(
            legacy_result, as_of=as_of,
            strategy_id=self.strategy_id, sleeve_id=self.sleeve_id,
        )

    def to_reviews(self, legacy_result: Dict[str, Any], as_of: str = "") -> List[StrategyReview]:
        return reviews_from_legacy(
            legacy_result, as_of=as_of, strategy_id=self.strategy_id,
        )
