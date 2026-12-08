"""trend-pullback-v1：3–10 日趋势回踩。"""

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
from dss.strategies.common import apply_mcap_floor, common_eligible


class TrendPullbackStrategy:
    metadata = StrategyMetadata(
        strategy_id="trend-pullback-v1",
        name="趋势回踩",
        horizon=Horizon.SHORT_1_10D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "momentum-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.40,
        max_hold_days=10,
        benchmark="000300.SH",
        version="1.0.0",
    )

    def __init__(self):
        self.last_funnel: Dict[str, int] = {}

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        features = snapshot.features or {}
        eligible = [
            c for c, f in features.items()
            if common_eligible(c, f, as_of=snapshot.trade_date)[0]
        ]
        eligible = apply_mcap_floor(features, eligible)
        self.last_funnel = {"total": len(features), "common": len(eligible)}
        return eligible

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        features = snapshot.features or {}
        signals: List[Signal] = []
        for code in self.build_universe(snapshot, portfolio):
            f = features[code]
            ma5, ma10, ma20, ma60 = f.get("ma5"), f.get("ma10"), f.get("ma20"), f.get("ma60")
            if None in (ma5, ma10, ma20, ma60):
                continue
            if not (float(ma20) > float(ma60)):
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
            signals.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=0.6,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="trend-pullback",
                reason="趋势回踩：MA20>MA60、回踩 MA5/10、RSI6 30-45、止跌阳线",
                evidence={
                    "rsi6": float(rsi6),
                    "near_ma_pct": round(near_ma * 100, 2),
                    "vol_ratio": f.get("vol_ratio"),
                    "swing_low_10": swing_low,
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
        stop = float(position.stop_price or position.entry_price * 0.95)
        risk = max(float(position.entry_price) - stop, 0.0)
        highest = float(position.highest_price or position.entry_price)
        if current <= stop:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="STOP_LOSS", exit_price=current, urgency="high",
            )
        if risk > 0 and highest >= position.entry_price + risk and current <= position.entry_price:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="BREAKEVEN_STOP", exit_price=current, urgency="high",
            )
        ma10 = f.get("ma10")
        if ma10 is not None and current < float(ma10):
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="MA10_TRAIL", exit_price=current,
            )
        held_map = snapshot.index_state.get("trading_days_map") or {}
        held = int(
            held_map.get(position.position_id, snapshot.index_state.get("trading_days_held", 0)) or 0
        )
        if held >= self.metadata.max_hold_days:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="TIME_STOP", exit_price=current,
            )
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.HOLD, reason="HOLD",
        )

    def plan_exit(self, position: Position, snapshot: MarketSnapshot) -> Optional[Dict[str, Any]]:
        review = self.review_position(position, snapshot)
        if review.action == SignalAction.HOLD:
            return None
        return {"action": review.action.value, "reason": review.reason, "exit_price": review.exit_price}
