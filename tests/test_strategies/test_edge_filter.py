import pytest

from dss.strategies.edge import (
    SignalBudget,
    edge_cost_ratio,
    passes_edge_filter,
    round_trip_cost_pct,
)


def test_cost_estimate_and_edge_filter_boundaries():
    cost = round_trip_cost_pct(extra_slippage_pct=0.05)
    assert 0.1 < cost.cost_pct < 0.5
    assert passes_edge_filter(2 * cost.cost_pct, cost.cost_pct) is True
    assert passes_edge_filter(1.5 * cost.cost_pct, cost.cost_pct) is False
    assert edge_cost_ratio(0.6, 0.3) == pytest.approx(2.0)


def test_daily_limit_and_cooldown():
    budget = SignalBudget(max_per_day=3, cooldown_days=5)
    budget.start_day("20260105")
    codes = [f"{i:06d}.SZ" for i in range(10)]
    allowed = []
    for code in codes:
        if budget.allowed(code):
            budget.consume(code)
            allowed.append(code)
    assert allowed == codes[:3]
    assert budget.allowed("000009.SZ") is False

    budget.start_day("20260106")
    assert budget.allowed(codes[0]) is False  # 冷却期
    assert budget.allowed("000099.SZ") is True

    for day in ("20260107", "20260108", "20260109", "20260112", "20260113"):
        budget.start_day(day)
    assert budget.allowed(codes[0]) is True  # 5 个交易日后解冻
