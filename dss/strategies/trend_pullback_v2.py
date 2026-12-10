"""trend-pullback-v2：增加相对强度、量能与 regime 约束。"""

from __future__ import annotations

from typing import Any, Dict, List

from dss.domain.models import Horizon, MarketSnapshot, Signal, SignalAction, StrategyMetadata
from dss.strategies.edge import SignalBudget, passes_edge_filter, round_trip_cost_pct
from dss.strategies.trend_pullback import TrendPullbackStrategy


class TrendPullbackV2(TrendPullbackStrategy):
    metadata = StrategyMetadata(
        strategy_id="trend-pullback-v2",
        name="趋势回踩 v2",
        horizon=Horizon.SHORT_1_10D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.40,
        max_hold_days=10,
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
        if state.get("regime") == "crisis" or state.get("data_complete") is False:
            return []
        index_ret_20d = float(state.get("index_ret_20d", 0.0) or 0.0)
        self.budget.start_day(snapshot.trade_date)
        candidates: List[Signal] = []
        self.last_rejections = []

        for code in self.build_universe(snapshot, portfolio):
            if not self.budget.allowed(code):
                continue
            f = features[code]
            ma5, ma10, ma20, ma60 = f.get("ma5"), f.get("ma10"), f.get("ma20"), f.get("ma60")
            if None in (ma5, ma10, ma20, ma60) or not (float(ma20) > float(ma60)):
                continue
            close = float(f["close"])
            near_ma = min(abs(close / float(ma5) - 1), abs(close / float(ma10) - 1))
            if near_ma > 0.02:
                continue
            rsi6 = f.get("rsi6")
            if rsi6 is None or not 30 <= float(rsi6) <= 45:
                continue
            if close <= float(f.get("open") or close):
                continue
            if float(f.get("vol_ratio") or 99) > 1.2:
                self.last_rejections.append({"ts_code": code, "reason": "volume_expansion"})
                continue
            if float(f.get("ret_20d") or 0) < index_ret_20d:
                self.last_rejections.append({"ts_code": code, "reason": "relative_strength"})
                continue
            atr = float(f.get("atr14") or close * 0.02)
            swing_low = float(f.get("swing_low_10") or close - atr)
            stop = max(swing_low, close - 1.5 * atr)
            if stop >= close:
                continue
            high20 = float(f.get("high_20") or close * 1.05)
            target = min(high20, close + 2 * (close - stop))
            if target <= close:
                continue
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
                confidence=0.6,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="trend-pullback-v2",
                reason="趋势回踩v2：相对强度 + 量价确认",
                evidence={
                    "rsi6": float(rsi6),
                    "near_ma_pct": round(near_ma * 100, 2),
                    "vol_ratio": f.get("vol_ratio"),
                    "swing_low_10": swing_low,
                    "index_ret_20d": index_ret_20d,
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
