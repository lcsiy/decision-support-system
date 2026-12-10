"""momentum-daily-v1：1–2 日动量，14:30/次日开盘入场，次日收盘前退出。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from dss.domain.models import (
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)
from dss.strategies.common import apply_mcap_floor, common_eligible, top_fraction


class MomentumDailyStrategy:
    metadata = StrategyMetadata(
        strategy_id="momentum-daily-v1",
        name="日动量",
        horizon=Horizon.SHORT_1_2D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=2,
        benchmark="000300.SH",
        version="1.0.0",
    )

    def __init__(self):
        self.last_funnel: Dict[str, int] = {}
        self.last_candidates: List[str] = []

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        features = snapshot.features or {}
        funnel = {"total": len(features), "common": 0, "mcap": 0, "top": 0, "data_gap": 0}
        eligible = []
        for code, f in features.items():
            ok, reason = common_eligible(code, f, as_of=snapshot.trade_date)
            if ok:
                eligible.append(code)
                if reason == "data_gap_fallback":
                    funnel["data_gap"] += 1
        funnel["common"] = len(eligible)
        eligible = apply_mcap_floor(features, eligible)
        funnel["mcap"] = len(eligible)
        eligible.sort(key=lambda c: float(features[c].get("pct_chg") or 0), reverse=True)
        top = top_fraction(eligible, 0.10)
        funnel["top"] = len(top)
        self.last_funnel = funnel
        self.last_candidates = top
        return top

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        strategic = snapshot.index_state.get("strategic_score")
        if strategic is None or float(strategic) < 40:
            return []
        features = snapshot.features or {}
        signals: List[Signal] = []
        for code in self.build_universe(snapshot, portfolio):
            f = features[code]
            if float(f.get("vol_ratio") or 0) < 1.5:
                continue
            if float(f.get("close_pos") or 0) < 0.70:
                continue
            if f.get("is_limit_up") or f.get("is_one_word") or f.get("suspended"):
                continue
            entry = float(f["close"])
            atr = float(f.get("atr14") or entry * 0.02)
            stop = max(entry * 0.98, entry - atr)
            target = min(entry * 1.03, entry + 1.5 * atr)
            if stop >= entry or target <= entry:
                continue
            signals.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=min(1.0, 0.5 + float(strategic) / 200),
                entry_price=entry,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="momentum-daily",
                reason="日动量：池内前10% + 量比>1.5 + 收盘上30%",
                evidence={
                    "funnel": self.last_funnel,
                    "strategic_score": float(strategic),
                    "vol_ratio": f.get("vol_ratio"),
                    "close_pos": f.get("close_pos"),
                    "overnight_gap_risk_pct": round(atr / entry * 100, 2),
                    "first_day_stop_disabled": True,
                },
            ))
        return signals

    def review_position(self, position: Position, snapshot: MarketSnapshot) -> StrategyReview:
        f = (snapshot.features or {}).get(position.ts_code, {})
        current = float(f.get("close") or 0)
        if current <= 0:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.HOLD, reason="no_price",
            )
        if str(position.entry_date) >= str(snapshot.trade_date):
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.HOLD, reason="T+1",
            )
        stop = float(position.stop_price or position.entry_price * 0.98)
        target = float(f.get("target_price") or position.entry_price * 1.03)
        if current <= stop:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="STOP_LOSS", exit_price=current, urgency="high",
            )
        if current >= target:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="TAKE_PROFIT", exit_price=current,
            )
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.SELL,
            reason="NEXT_DAY_EXIT", exit_price=current,
        )

    def plan_exit(self, position: Position, snapshot: MarketSnapshot) -> Optional[Dict[str, Any]]:
        review = self.review_position(position, snapshot)
        if review.action == SignalAction.HOLD:
            return None
        return {"action": review.action.value, "reason": review.reason, "exit_price": review.exit_price}
