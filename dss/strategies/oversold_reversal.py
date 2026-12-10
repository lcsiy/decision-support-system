"""oversold-reversal-v1：超跌 setup 后次日确认才入场，1–5 日反弹。"""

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


class OversoldReversalStrategy:
    metadata = StrategyMetadata(
        strategy_id="oversold-reversal-v1",
        name="超跌反弹",
        horizon=Horizon.SHORT_1_5D,
        universe_policy={"boards": ["main"], "min_list_days": 365, "min_amount_ma20": 1e8},
        regime_policy={"policy": "oversold-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=5,
        benchmark="000300.SH",
        version="1.0.0",
    )

    def __init__(self):
        self.last_funnel: Dict[str, int] = {}

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        features = snapshot.features or {}
        eligible = [
            c for c, f in features.items()
            if common_eligible(c, f, as_of=snapshot.trade_date, min_list_days=365)[0]
        ]
        eligible = apply_mcap_floor(features, eligible)
        self.last_funnel = {"total": len(features), "common": len(eligible)}
        return eligible

    def _panic(self, snapshot: MarketSnapshot) -> bool:
        state = snapshot.index_state or {}
        breadth = state.get("breadth_today")
        if breadth is not None and float(breadth) < 0.20:
            return True
        limit_down = float(state.get("limit_down_count", 0) or 0)
        avg_limit_down = float(state.get("limit_down_avg20", 0) or 0)
        return limit_down > 0 and avg_limit_down > 0 and limit_down > 2 * avg_limit_down

    def _setup(self, f: Dict[str, Any], snapshot: MarketSnapshot) -> bool:
        rsi2 = f.get("rsi2")
        bias = f.get("bias20")
        boll = f.get("boll_lower")
        oversold = (
            (rsi2 is not None and float(rsi2) < 10)
            or (bias is not None and float(bias) <= -8.0)
            or (boll is not None and float(f.get("close") or 0) < float(boll))
        )
        capitulation = float(f.get("vol_ratio") or 0) > 1.5
        return bool(oversold and capitulation and self._panic(snapshot))

    def _confirmed(self, f: Dict[str, Any]) -> bool:
        close = float(f.get("close") or 0)
        prev_high = f.get("prev_high")
        open_ = float(f.get("open") or close)
        low = float(f.get("low") or close)
        if prev_high is not None and close > float(prev_high):
            return True
        # 反包/长下影：收阳且下影超过实体
        body = abs(close - open_)
        lower_shadow = min(close, open_) - low
        return close > open_ and lower_shadow > body

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        features = snapshot.features or {}
        state = snapshot.index_state or {}
        if state.get("regime") == "crisis":
            return []
        signals: List[Signal] = []
        for code in self.build_universe(snapshot, portfolio):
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
            signals.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=0.55,
                entry_price=close,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="oversold",
                reason="超跌 setup + 次日确认（反包/收复前高/长下影）",
                evidence={
                    "rsi2": f.get("rsi2"),
                    "bias20": f.get("bias20"),
                    "vol_ratio": f.get("vol_ratio"),
                    "panic": True,
                    "confirmation": "close>prev_high_or_reversal_candle",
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
        ma5, ma10 = f.get("ma5"), f.get("ma10")
        if ma5 is not None and current >= float(ma5):
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="TARGET_MA5", exit_price=current,
            )
        if ma10 is not None and current >= float(ma10):
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="TARGET_MA10", exit_price=current,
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
