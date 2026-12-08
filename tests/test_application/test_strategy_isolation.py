from dss.application.use_cases import GenerateSignals
from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    Signal,
    SignalAction,
    StrategyMetadata,
)
from dss.kernel.registry import StrategyRegistry


class Clock:
    def now_iso(self):
        return "2026-01-05T14:30:00"

    def today(self):
        return "20260105"


def meta(sid):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
    )


class Good:
    metadata = meta("good")

    def build_universe(self, snapshot, portfolio):
        assert "equity" in portfolio
        return ["000001.SZ"]

    def generate_signals(self, snapshot, portfolio):
        return [Signal(
            strategy_id="good", ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of,
        )]

    def review_position(self, position, snapshot):
        return None

    def plan_exit(self, position, snapshot):
        return None


class Mutator(Good):
    metadata = meta("mutator")

    def generate_signals(self, snapshot, portfolio):
        portfolio["equity"] = 1  # 只读视图应拒绝
        return []


class Reader(Good):
    metadata = meta("reader")

    def generate_signals(self, snapshot, portfolio):
        assert not hasattr(portfolio, "registry")
        assert not hasattr(portfolio, "broker")
        return []


def snapshot():
    bar = Bar(trade_date="20260105", open=10, high=11, low=9, close=10.5)
    return MarketSnapshot(
        as_of="2026-01-05T14:30:00", trade_date="20260105",
        source="fake", adjustment="none", is_intraday=False, bars=(bar,),
    )


def test_strategy_cannot_mutate_shared_portfolio():
    registry = StrategyRegistry()
    registry.register(Good())
    registry.register(Mutator())
    batch = GenerateSignals(registry).run(
        snapshot(),
        {"equity": 100000, "cash": 100000, "positions": [], "prices": {}, "sectors": {}},
    )
    assert len(batch.signals) == 1
    assert any(f["strategy_id"] == "mutator" for f in batch.failures)
    assert any(f["strategy_id"] == "good" for f in batch.failures) is False


def test_strategy_does_not_receive_infrastructure_handles():
    registry = StrategyRegistry()
    registry.register(Reader())
    batch = GenerateSignals(registry).run(
        snapshot(),
        {"equity": 100000, "cash": 100000, "positions": [], "prices": {}, "sectors": {}},
    )
    assert batch.failures == []
