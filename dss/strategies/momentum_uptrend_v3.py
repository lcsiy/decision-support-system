"""实验：momentum-uptrend-v3（仅 uptrend + 战略分>=60）。"""

from __future__ import annotations

from typing import Any, Dict, List

from dss.domain.models import Horizon, MarketSnapshot, Signal, StrategyMetadata
from dss.strategies.momentum_v2 import MomentumDailyV2


class MomentumUptrendV3(MomentumDailyV2):
    metadata = StrategyMetadata(
        strategy_id="momentum-uptrend-v3",
        name="上升趋势动量 v3（实验）",
        horizon=Horizon.SHORT_1_2D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "uptrend-momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=2,
        benchmark="000300.SH",
        version="3.0.0-experimental",
    )

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        state = snapshot.index_state or {}
        if state.get("regime") != "uptrend":
            return []
        if float(state.get("strategic_score", 0) or 0) < 60:
            return []
        return super().generate_signals(snapshot, portfolio)
