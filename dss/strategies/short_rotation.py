"""主板短线轮动。只使用决策时点已知的截面，每个策略每天至多入选一只。"""
from __future__ import annotations

from math import isfinite
from statistics import median

from dss.domain.models import Horizon, Signal, SignalAction, StrategyMetadata, StrategyReview
from dss.strategies.common import common_eligible
from dss.strategies.edge import SignalBudget


def _metadata(sid, name, risk=0.0035):
    return StrategyMetadata(
        strategy_id=sid, name=name, horizon=Horizon.SHORT_1_5D,
        universe_policy={"boards": ["main"], "min_list_days": 180, "min_amount_ma20": 20_000_000},
        regime_policy={"policy": "rotation-v1"},
        risk_profile={"risk_per_trade_pct": risk, "max_position_pct": 0.20,
                      "account_sizing": True, "max_round_trip_pct": 0.30},
        capital_weight=0.50, max_hold_days=5, version="1.0.0",
    )


def _ranks(codes, value):
    """同值取平均分位，结果与行情返回顺序无关。"""
    pairs = sorted((value(c), c) for c in codes)
    ranks = {}
    start = 0
    while start < len(pairs):
        end = start + 1
        while end < len(pairs) and pairs[start][0] == pairs[end][0]:
            end += 1
        for _, code in pairs[start:end]:
            ranks[code] = (start + end + 1) / (2 * len(pairs))
        start = end
    return ranks


class _Rotation:
    amount_weight = 1
    weak_market_action = None
    stop_fraction = 0.04
    target_fraction = 0.06

    def __init__(self):
        self.budget = SignalBudget(max_per_day=1, cooldown_days=5)

    def build_universe(self, snapshot, portfolio):
        pool = []
        required = ("close", "pct_chg", "vol_ratio", "ret_20d", "atr14", "amount",
                    "amount_ma20", "total_mv", "listed_days")
        for code, f in snapshot.features.items():
            if any(f.get(k) is None or not isfinite(f[k]) for k in required):
                continue
            if (f["close"] < 3 or abs(f["pct_chg"]) >= 9.6 or f["amount"] < 5_000_000
                    or min(f["total_mv"], f["vol_ratio"], f["atr14"]) <= 0):
                continue
            ok, _ = common_eligible(code, f, as_of=snapshot.trade_date,
                                    min_amount_ma20=self.metadata.universe_policy["min_amount_ma20"])
            if ok:
                pool.append(code)
        return pool

    def is_weak(self, small, features, index_return):
        small_return = median(features[c]["ret_20d"] for c in small)
        return index_return <= -3 or small_return <= -5

    def generate_signals(self, snapshot, portfolio):
        self.budget.start_day(snapshot.trade_date)
        if not self.budget.remaining:
            return []
        pool = self.build_universe(snapshot, portfolio)
        f = snapshot.features
        size = _ranks(pool, lambda c: f[c]["total_mv"])
        amount = _ranks(pool, lambda c: f[c]["amount_ma20"])
        defensive = False
        if self.weak_market_action and pool:
            # 两条规则有共同的小盘暴露。以当日合格池中市值最小的 300 只监测风格回撤。
            small = sorted(pool, key=lambda c: (f[c]["total_mv"], c))[:300]
            index_return = snapshot.index_state.get("index_ret_20d")
            if index_return is None or not isfinite(index_return):
                return []
            defensive = self.is_weak(small, f, index_return)
            if defensive and self.weak_market_action == "skip":
                return []
        if defensive:
            volatility = _ranks(pool, lambda c: f[c]["atr14"] / f[c]["close"])
            scores = {c: volatility[c] - size[c] for c in pool}
        else:
            factor = self.factor(pool, f)
            scores = {c: size[c] + self.amount_weight * amount[c] + factor[c] for c in pool}
        held = {p.ts_code for p in portfolio.get("positions", ())}
        candidates = [(scores[c], c) for c in pool
                      if abs(f[c]["pct_chg"]) < 5 and f[c]["vol_ratio"] < 1.5
                      and c not in held and self.budget.allowed(c)]
        if not candidates:
            return []
        score, code = min(candidates)
        row = f[code]
        price = row["close"]
        self.budget.consume(code)
        return [Signal(
            self.metadata.strategy_id, code, SignalAction.BUY, snapshot.as_of,
            confidence=0.5, entry_price=price,
            stop_price=round(price * (1 - self.stop_fraction), 2),
            target_price=round(price * (1 + self.target_fraction), 2),
            sleeve_id=self.metadata.strategy_id, horizon=self.metadata.horizon,
            reason="弱市大盘低波轮动" if defensive else self.metadata.name,
            evidence={"defensive": defensive, "rank_score": round(score, 6), "universe_size": len(pool),
                      "size_rank": round(size[code], 5), "amount_rank": round(amount[code], 5),
                      "ret_20d": row["ret_20d"], "vol_ratio": row["vol_ratio"],
                      "atr_pct": round(100 * row["atr14"] / price, 3)},
        )]

    def review_position(self, position, snapshot):
        px = snapshot.features.get(position.ts_code, {}).get("close")
        held = snapshot.index_state.get("trading_days_map", {}).get(position.position_id, 0)
        reason = "HOLD"
        if not px or not isfinite(px) or px <= 0:
            reason = "no_price"
        elif position.entry_date >= snapshot.trade_date:
            reason = "T+1"
        elif px <= (position.stop_price or position.entry_price * (1 - self.stop_fraction)):
            reason = "STOP_LOSS"
        elif px >= round(position.entry_price * (1 + self.target_fraction), 2):
            reason = "TARGET"
        elif held >= self.metadata.max_hold_days:
            reason = "TIME_STOP"
        sell = reason in {"STOP_LOSS", "TARGET", "TIME_STOP"}
        return StrategyReview(
            self.metadata.strategy_id, position.ts_code, snapshot.as_of,
            SignalAction.SELL if sell else SignalAction.HOLD, reason,
            exit_price=px if sell else None, urgency="high" if reason == "STOP_LOSS" else "normal",
        )

    def plan_exit(self, position, snapshot):
        review = self.review_position(position, snapshot)
        if review.action == SignalAction.SELL:
            return {"action": "SELL", "reason": review.reason, "exit_price": review.exit_price}
        return None


class QuietRotation(_Rotation):
    metadata = _metadata("quiet-rotation-v1", "小盘缩量轮动")

    def factor(self, pool, f):
        volume = _ranks(pool, lambda c: f[c]["vol_ratio"])
        volatility = _ranks(pool, lambda c: f[c]["atr14"] / f[c]["close"])
        return {c: volume[c] - volatility[c] for c in pool}


class PullbackRotation(_Rotation):
    metadata = _metadata("pullback-rotation-v1", "小盘回撤轮动")

    def factor(self, pool, f):
        return _ranks(pool, lambda c: f[c]["ret_20d"])


class SizeRotation(_Rotation):
    metadata = _metadata("size-rotation-v1", "小盘分散轮动", risk=0.005)
    amount_weight = 0

    def factor(self, pool, f):
        return dict.fromkeys(pool, 0)


class AdaptiveQuietRotation(QuietRotation):
    metadata = _metadata("adaptive-quiet-v1", "缩量轮动")
    weak_market_action = "large_low_volatility"


class AdaptivePullbackRotation(PullbackRotation):
    metadata = _metadata("adaptive-pullback-v1", "回撤轮动")
    weak_market_action = "skip"


class _StyleGuard:
    """小盘近月回撤且最近一周仍在走弱时，控制共同风格风险。"""

    def is_weak(self, small, features, index_return):
        recent = [features[c].get("ret_5d") for c in small]
        if any(v is None or not isfinite(v) for v in recent):
            return True
        return median(features[c]["ret_20d"] for c in small) <= -5 and median(recent) < 0


class GuardedQuiet(_StyleGuard, QuietRotation):
    metadata = _metadata("guarded-quiet-v1", "缩量与低波切换")
    weak_market_action = "large_low_volatility"


class GuardedSize(_StyleGuard, SizeRotation):
    metadata = _metadata("guarded-size-v1", "小市值分散轮动")
    weak_market_action = "skip"


class GuardedPullback(_StyleGuard, PullbackRotation):
    metadata = _metadata("guarded-pullback-v1", "回撤与低波切换")
    weak_market_action = "large_low_volatility"


class SizeSwitch(_StyleGuard, SizeRotation):
    metadata = _metadata("size-switch-v1", "小市值与大盘低波轮动")
    weak_market_action = "large_low_volatility"
