"""oversold-reversal-v2：成本感知、风险单元与 RSI 退出。"""

from __future__ import annotations

from typing import Any, Dict, List

from dss.domain.models import (
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)
from dss.strategies.edge import SignalBudget, passes_edge_filter, round_trip_cost_pct
from dss.strategies.oversold_reversal import OversoldReversalStrategy


class OversoldReversalV2(OversoldReversalStrategy):
    metadata = StrategyMetadata(
        strategy_id="oversold-reversal-v2",
        name="超跌反弹 v2",
        horizon=Horizon.SHORT_1_5D,
        universe_policy={"boards": ["main"], "min_list_days": 365, "min_amount_ma20": 1e8},
        regime_policy={"policy": "oversold-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=5,
        benchmark="000300.SH",
        version="2.0.0",
    )

    def __init__(self):
        super().__init__()
        self.budget = SignalBudget(max_per_day=3, cooldown_days=5)
        self.cost = round_trip_cost_pct()
        self.last_rejections: List[Dict[str, Any]] = []

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        features = snapshot.features or {}
        state = snapshot.index_state or {}
        if state.get("regime") == "crisis":
            return []
        self.budget.start_day(snapshot.trade_date)
        candidates: List[Signal] = []
        self.last_rejections = []

        for code in self.build_universe(snapshot, portfolio):
            if not self.budget.allowed(code):
                continue
            f = features[code]
            if not self._setup(f, snapshot):
                continue
            if not self._confirmed(f):
                continue
            close = float(f["close"])
            atr = float(f.get("atr14") or close * 0.02)
            signal_low = float(f.get("low") or close - atr)
            stop = max(min(signal_low, close - 1.5 * atr), close * 0.95)
            if stop >= close:
                continue
            ma5 = f.get("ma5")
            target = float(ma5) if ma5 is not None and float(ma5) > close else close + 1.5 * (close - stop)
            expected_edge = (target - close) / close * 100
            if not passes_edge_filter(expected_edge, self.cost.cost_pct):
                self.last_rejections.append({
                    "ts_code": code, "reason": "edge_below_cost",
                    "expected_edge_pct": expected_edge, "cost_pct": self.cost.cost_pct,
                })
                continue
            candidates.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=0.55,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="oversold-v2",
                reason="超跌反弹v2：setup + 次日确认 + 成本覆盖",
                evidence={
                    "rsi2": f.get("rsi2"),
                    "bias20": f.get("bias20"),
                    "vol_ratio": f.get("vol_ratio"),
                    "panic": True,
                    "confirmation": "close>prev_high_or_reversal_candle",
                    "expected_edge_pct": round(expected_edge, 4),
                    "cost_pct": self.cost.cost_pct,
                    "edge_cost_ratio": round(expected_edge / self.cost.cost_pct, 3),
                },
            ))

        candidates.sort(
            key=lambda s: (
                -float(s.evidence.get("edge_cost_ratio", 0)),
                -s.confidence,
                s.ts_code,
            )
        )
        selected = []
        for signal in candidates:
            if not self.budget.allowed(signal.ts_code):
                continue
            self.budget.consume(signal.ts_code)
            selected.append(signal)
        return selected

    def review_position(self, position: Position, snapshot: MarketSnapshot) -> StrategyReview:
        review = super().review_position(position, snapshot)
        if review.action != SignalAction.HOLD:
            return review
        f = (snapshot.features or {}).get(position.ts_code, {})
        rsi2 = f.get("rsi2")
        current = float(f.get("close") or 0)
        if rsi2 is not None and float(rsi2) > 60 and current > 0:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id,
                ts_code=position.ts_code,
                as_of=snapshot.as_of,
                action=SignalAction.SELL,
                reason="TARGET_RSI2",
                exit_price=current,
            )
        return review
