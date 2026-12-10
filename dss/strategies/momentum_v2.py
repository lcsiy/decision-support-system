"""momentum-daily-v2：成本感知、低换手版本。"""

from __future__ import annotations

from typing import Any, Dict, List

from dss.domain.models import Horizon, MarketSnapshot, Signal, SignalAction, StrategyMetadata
from dss.strategies.edge import SignalBudget, passes_edge_filter, round_trip_cost_pct
from dss.strategies.momentum import MomentumDailyStrategy


class MomentumDailyV2(MomentumDailyStrategy):
    metadata = StrategyMetadata(
        strategy_id="momentum-daily-v2",
        name="日动量 v2",
        horizon=Horizon.SHORT_1_2D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=2,
        benchmark="000300.SH",
        version="2.0.0",
    )

    def __init__(self):
        super().__init__()
        self.budget = SignalBudget(max_per_day=3, cooldown_days=5)
        self.cost = round_trip_cost_pct()
        self.last_rejections: List[Dict[str, Any]] = []

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        strategic = snapshot.index_state.get("strategic_score")
        if strategic is None or float(strategic) < 40:
            return []
        features = snapshot.features or {}
        self.budget.start_day(snapshot.trade_date)
        candidates: List[Signal] = []
        self.last_rejections = []

        for code in self.build_universe(snapshot, portfolio):
            if not self.budget.allowed(code):
                continue
            f = features[code]
            if float(f.get("vol_ratio") or 0) < 1.5:
                self.last_rejections.append({"ts_code": code, "reason": "volume"})
                continue
            if float(f.get("close_pos") or 0) < 0.70:
                self.last_rejections.append({"ts_code": code, "reason": "close_position"})
                continue
            if f.get("is_limit_up") or f.get("is_one_word") or f.get("suspended"):
                self.last_rejections.append({"ts_code": code, "reason": "not_tradable"})
                continue
            entry = float(f["close"])
            atr = float(f.get("atr14") or entry * 0.02)
            expected_edge = min(3.0, 1.5 * atr / entry * 100) if entry > 0 else 0.0
            if not passes_edge_filter(expected_edge, self.cost.cost_pct):
                self.last_rejections.append({
                    "ts_code": code, "reason": "edge_below_cost",
                    "expected_edge_pct": expected_edge, "cost_pct": self.cost.cost_pct,
                })
                continue
            stop = max(entry * 0.98, entry - atr)
            target = min(entry * 1.03, entry + 1.5 * atr)
            if stop >= entry or target <= entry:
                continue
            candidates.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=min(1.0, 0.5 + float(strategic) / 200),
                entry_price=entry,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="momentum-daily-v2",
                reason="日动量v2：成本覆盖 + 量价确认",
                evidence={
                    "funnel": self.last_funnel,
                    "strategic_score": float(strategic),
                    "vol_ratio": f.get("vol_ratio"),
                    "close_pos": f.get("close_pos"),
                    "overnight_gap_risk_pct": round(atr / entry * 100, 2),
                    "first_day_stop_disabled": True,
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
