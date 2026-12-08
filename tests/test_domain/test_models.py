import pytest

from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    OrderIntent,
    Signal,
    SignalAction,
    Sleeve,
    StrategyMetadata,
)


def metadata(**overrides):
    base = dict(
        strategy_id="momentum-daily-v1",
        name="日动量",
        horizon=Horizon.SHORT_1_2D,
        risk_profile={"risk_per_trade_pct": 0.005},
        capital_weight=0.2,
        max_hold_days=2,
    )
    base.update(overrides)
    return StrategyMetadata(**base)


def test_metadata_valid():
    m = metadata()
    assert m.horizon is Horizon.SHORT_1_2D


def test_metadata_rejects_bad_id_and_weight():
    with pytest.raises(ValueError):
        metadata(strategy_id="Momentum Daily")
    with pytest.raises(ValueError):
        metadata(capital_weight=1.2)
    with pytest.raises(ValueError):
        metadata(risk_profile={"risk_per_trade_pct": 0.2})
    with pytest.raises(ValueError):
        metadata(name=" ")
    with pytest.raises(ValueError):
        metadata(horizon="short_1_2d")
    with pytest.raises(ValueError):
        metadata(universe_policy=[])
    with pytest.raises(ValueError):
        metadata(regime_policy="momentum")
    with pytest.raises(ValueError):
        metadata(benchmark="")
    with pytest.raises(ValueError):
        metadata(version="1.0.0 beta")
    with pytest.raises(ValueError):
        metadata(max_hold_days=0)


def test_snapshot_latest():
    bar = Bar(trade_date="20260105", open=10, high=11, low=9, close=10.5)
    snap = MarketSnapshot(
        as_of="20260105T14:30:00", trade_date="20260105",
        source="realtime", adjustment="qfq", is_intraday=True, bars=(bar,),
    )
    assert snap.latest.close == 10.5
    assert snap.has_synthetic_today is False


def test_signal_validation():
    sig = Signal(
        strategy_id="momentum-daily-v1", ts_code="000001.SZ",
        action=SignalAction.BUY, as_of="20260105", confidence=0.6,
    )
    assert sig.action is SignalAction.BUY
    with pytest.raises(ValueError):
        Signal(strategy_id="momentum-daily-v1", ts_code="000001.SZ", action="BUY", as_of="x")


def test_order_intent_and_sleeve():
    intent = OrderIntent(
        intent_id="i1", strategy_id="momentum-daily-v1", sleeve_id="s1",
        ts_code="000001.SZ", side="buy", qty=100, price=10.0, as_of="20260105",
    )
    assert intent.qty == 100
    sleeve = Sleeve(
        sleeve_id="s1", strategy_id="momentum-daily-v1",
        capital_weight=0.2, nav=1_000_000, cash=200_000,
        risk_budget_pct=0.005, max_positions=3,
    )
    assert sleeve.max_positions == 3
