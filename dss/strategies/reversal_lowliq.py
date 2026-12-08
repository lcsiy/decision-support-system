"""reversal-lowliq-v1：横截面短期反转 + 低流动性溢价（实验）。

因子研究（2022–2025）显示：主板内低 20 日收益、低成交额/低市值的股票，
未来 3–10 日横截面收益显著高于高动量组；本策略用 5 日持有捕捉该反转。
"""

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
from dss.strategies.common import common_eligible
from dss.strategies.edge import SignalBudget, passes_edge_filter, round_trip_cost_pct


class ReversalLowLiquidityStrategy:
    metadata = StrategyMetadata(
        strategy_id="reversal-lowliq-v1",
        name="低流动性反转",
        horizon=Horizon.SHORT_1_5D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 1e8},
        regime_policy={"policy": "reversal-v1"},
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.20},
        capital_weight=0.20,
        max_hold_days=5,
        benchmark="000300.SH",
        version="1.0.0",
    )

    def __init__(self):
        self.budget = SignalBudget(max_per_day=3, cooldown_days=5)
        self.cost = round_trip_cost_pct()
        self.last_funnel: Dict[str, int] = {}
        self.last_rejections: List[Dict[str, Any]] = []

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        features = snapshot.features or {}
        eligible = []
        for code, f in features.items():
            ok, _ = common_eligible(code, f, as_of=snapshot.trade_date)
            if not ok:
                continue
            amount = float(f.get("amount_ma20") or 0)
            if amount < 1e8:
                continue
            eligible.append(code)
        # 低成交额组（在合格池内取最低 30%），再按 20 日跌幅排序
        eligible.sort(key=lambda c: float(features[c].get("amount_ma20") or 0))
        low_liquidity = eligible[:max(1, int(len(eligible) * 0.30))]
        low_liquidity.sort(key=lambda c: float(features[c].get("ret_20d") or 0))
        self.last_funnel = {
            "total": len(features), "eligible": len(eligible),
            "low_liquidity": len(low_liquidity),
        }
        return low_liquidity

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        features = snapshot.features or {}
        state = snapshot.index_state or {}
        # 横截面反转在 downtrend/crisis 会持续接飞刀；只在 uptrend/range 交易
        if state.get("regime") in ("crisis", "downtrend") or state.get("data_complete") is False:
            return []
        self.budget.start_day(snapshot.trade_date)
        candidates: List[Signal] = []
        self.last_rejections = []

        for code in self.build_universe(snapshot, portfolio):
            if not self.budget.allowed(code):
                continue
            f = features[code]
            ret20 = f.get("ret_20d")
            if ret20 is None or float(ret20) >= 0:
                continue
            if float(f.get("pct_chg") or 0) <= -9.7:
                self.last_rejections.append({"ts_code": code, "reason": "limit_down"})
                continue
            if f.get("is_limit_up") or f.get("is_one_word") or f.get("suspended"):
                continue
            close = float(f["close"])
            atr = float(f.get("atr14") or close * 0.02)
            # 保守预期：历史低流动性/低动量组 5 日毛收益约 1.5–3%，取 1.0% 下限
            expected_edge = 1.0
            if not passes_edge_filter(expected_edge, self.cost.cost_pct):
                self.last_rejections.append({
                    "ts_code": code, "reason": "edge_below_cost",
                    "expected_edge_pct": expected_edge, "cost_pct": self.cost.cost_pct,
                })
                continue
            stop = max(close * 0.95, close - 1.5 * atr)
            target = close * 1.03
            candidates.append(Signal(
                strategy_id=self.metadata.strategy_id,
                ts_code=code,
                action=SignalAction.BUY,
                as_of=snapshot.as_of,
                confidence=min(1.0, 0.5 + abs(float(ret20)) / 40),
                entry_price=close,
                stop_price=stop,
                target_price=target,
                horizon=self.metadata.horizon,
                sleeve_id="reversal-lowliq",
                reason="低流动性 + 20日超跌反转",
                evidence={
                    "ret_20d": float(ret20),
                    "bias20": f.get("bias20"),
                    "amount_ma20": f.get("amount_ma20"),
                    "vol_ratio": f.get("vol_ratio"),
                    "expected_edge_pct": expected_edge,
                    "cost_pct": self.cost.cost_pct,
                    "edge_cost_ratio": round(expected_edge / self.cost.cost_pct, 3),
                },
            ))

        candidates.sort(
            key=lambda s: (
                float(s.evidence.get("ret_20d", 0)),
                float(s.evidence.get("amount_ma20", 0)),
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
        if current <= stop:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="STOP_LOSS", exit_price=current, urgency="high",
            )
        target = float(position.entry_price) * 1.03
        if current >= target:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL,
                reason="TARGET_3PCT", exit_price=current,
            )
        held_map = snapshot.index_state.get("trading_days_map") or {}
        held = int(held_map.get(position.position_id, snapshot.index_state.get("trading_days_held", 0)) or 0)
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

    def plan_exit(self, position: Position, snapshot: MarketSnapshot):
        review = self.review_position(position, snapshot)
        if review.action == SignalAction.HOLD:
            return None
        return {"action": review.action.value, "reason": review.reason, "exit_price": review.exit_price}
