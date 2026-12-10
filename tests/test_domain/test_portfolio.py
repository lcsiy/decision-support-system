import pytest

from dss.domain.models import Horizon, Signal, SignalAction, Sleeve, StrategyMetadata
from dss.domain.portfolio import (
    Candidate,
    ConcentrationLimits,
    PortfolioAllocator,
    check_concentration,
    rank_signals,
    sleeve_budget,
)
from dss.kernel.registry import StrategyRegistry


def sleeve(sid="momentum", weight=0.4, nav=1_000_000, cash=400_000):
    return Sleeve(
        sleeve_id=sid, strategy_id=f"{sid}-strategy", capital_weight=weight,
        nav=nav, cash=cash, risk_budget_pct=0.005, max_positions=3,
    )


def test_weights_over_100_rejected():
    with pytest.raises(ValueError):
        PortfolioAllocator({"a": sleeve("a", 0.7), "b": sleeve("b", 0.7)})


def test_target_cash_and_rebalance_constrained():
    allocator = PortfolioAllocator({"a": sleeve("a", 0.4), "b": sleeve("b", 0.4)}, cash_buffer_pct=0.1)
    targets = allocator.target_cash(1_000_000)
    assert targets["a"] == pytest.approx(360_000)
    plan = allocator.rebalance(1_000_000, {"a": 100_000, "b": 100_000})
    assert plan.constrained is True
    assert plan.deltas["a"] == pytest.approx(260_000)
    assert plan.deltas["b"] == pytest.approx(260_000)


def test_sleeve_budget_capped_by_cash():
    budget = sleeve_budget(sleeve(), nav=1_000_000, cash=50_000)
    assert budget.risk_budget == pytest.approx(5_000)
    assert budget.max_position_notional == pytest.approx(200_000)
    assert budget.tradable_cash == 50_000


class P:
    def __init__(self, ts_code, correlation=0.0):
        self.ts_code = ts_code
        self.correlation = correlation


def test_concentration_limits():
    limits = ConcentrationLimits(max_sector_positions=1)
    positions = [P("000001.SZ")]
    sectors = {"000001.SZ": "银行", "000002.SZ": "银行"}
    assert check_concentration(Candidate("000002.SZ", "银行"), positions, sectors, limits).allowed is False
    assert check_concentration(Candidate("000002.SZ", "科技"), positions, sectors, limits).allowed is True

    assert check_concentration(
        Candidate("000001.SZ", "银行"), positions, sectors, limits,
    ).reasons == ("max_same_stock",)

    corr_limits = ConcentrationLimits(max_correlated_positions=1)
    assert check_concentration(
        Candidate("000003.SZ", "科技", correlation=0.9),
        [P("000001.SZ", correlation=0.9)], sectors, corr_limits,
    ).allowed is False


def meta(sid, weight):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=weight, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
    )


class S:
    def __init__(self, sid, weight):
        self.metadata = meta(sid, weight)

    def build_universe(self, snapshot, portfolio): return []
    def generate_signals(self, snapshot, portfolio): return []
    def review_position(self, position, snapshot): return None
    def plan_exit(self, position, snapshot): return None


def test_rank_signals_priority():
    registry = StrategyRegistry()
    registry.register(S("a", 0.4))
    registry.register(S("b", 0.2))
    a = Signal(strategy_id="a", ts_code="000001.SZ", action=SignalAction.BUY, as_of="x", confidence=0.5)
    b = Signal(strategy_id="b", ts_code="000002.SZ", action=SignalAction.BUY, as_of="x", confidence=0.9)
    ranked = rank_signals([a, b], registry)
    assert [s.strategy_id for s in ranked] == ["b", "a"]
    # 权重影响同置信度排序
    a2 = Signal(strategy_id="a", ts_code="000003.SZ", action=SignalAction.BUY, as_of="x", confidence=0.5)
    b2 = Signal(strategy_id="b", ts_code="000004.SZ", action=SignalAction.BUY, as_of="x", confidence=0.5)
    assert rank_signals([b2, a2], registry)[0].strategy_id == "a"
