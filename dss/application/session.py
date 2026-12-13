"""日常决策与历史回放共用的交易日、组合市值和分策略预算。"""
from collections import defaultdict
from dataclasses import replace

from dss.domain.models import Sleeve


def review_snapshot(snapshot, positions, sessions):
    held = {p.position_id: sum(p.entry_date < day <= snapshot.trade_date for day in sessions)
            for p in positions}
    return replace(snapshot, index_state={**snapshot.index_state, "trading_days_map": held})


def marked_portfolio(positions, cash, marks, sales):
    """按卖出后的可用现金和剩余市值分配。观察模式也预演同样的卖出。"""
    sold = {s["position_id"] for s in sales}
    remaining = [p for p in positions if p.position_id not in sold]
    cash += sum(s["proceeds"] for s in sales)
    equity = cash + sum(p.qty * marks[p.ts_code] for p in remaining)
    return dict(positions=remaining, cash=round(cash, 2), equity=round(equity, 2), prices=marks)


def capital_sleeves(registry, sleeve_ids, portfolio, buffer, max_positions):
    used = defaultdict(float)
    for pos in portfolio["positions"]:
        adjustment = portfolio.get("position_adjustments", {}).get(pos.position_id, 0)
        used[pos.sleeve_id] += pos.qty * portfolio["prices"][pos.ts_code] + adjustment
    sleeves = {}
    for strategy in registry.enabled():
        meta = strategy.metadata
        key = sleeve_ids[meta.strategy_id]
        if key in sleeves:
            raise ValueError(f"重复的子账户 {key}")
        capital = max(0.0, portfolio["equity"]) * (1-buffer) * meta.capital_weight
        sleeves[key] = Sleeve(
            key, meta.strategy_id, meta.capital_weight, capital, max(0, capital-used[key]),
            meta.risk_profile.get("risk_per_trade_pct", 0.005),
            min(max_positions, meta.risk_profile.get("max_positions", 3)) if meta.risk_profile.get("allocation") == "active-short"
            else max_positions,
        )
    return sleeves
