import pytest

from dss.domain.models import MarketSnapshot, Position, SignalAction
from dss.kernel.config import StrategyManifest
from dss.kernel.registry import StrategyRegistry
from dss.strategies.edge import round_trip_cost_pct
from dss.strategies.momentum_v2 import MomentumDailyV2
from dss.strategies.oversold_reversal_v2 import OversoldReversalV2
from dss.strategies.trend_pullback_v2 import TrendPullbackV2


def feat(**overrides):
    base = dict(
        open=10.0, high=10.5, low=9.8, close=10.2, pct_chg=5.0,
        vol_ratio=1.8, close_pos=0.8, ma5=10.1, ma10=10.0, ma20=9.8, ma60=9.5,
        atr14=0.3, rsi6=50.0, rsi2=50.0, bias20=0.0, boll_lower=9.0,
        prev_high=10.0, high_20=11.0, swing_low_10=9.5, ret_20d=8.0,
        total_mv=1e10, listed_days=500, amount_ma20=2e8,
        is_st=False, suspended=False, is_limit_up=False, is_one_word=False,
        in_earnings_window=False, in_unlock_window=False, data_gap="", stale=False,
    )
    base.update(overrides)
    return base


def snapshot(features, strategic=70, state=None):
    return MarketSnapshot(
        as_of="2026-01-05T14:30:00", trade_date="20260105",
        source="fake", adjustment="none", is_intraday=True,
        features=features,
        index_state={"strategic_score": strategic, "regime": "range",
                     "data_complete": True, "index_ret_20d": 0.0, **(state or {})},
    )


def test_cost_filter_rejects_low_edge():
    strategy = MomentumDailyV2()
    low = {"000001.SZ": feat(pct_chg=5.0, atr14=0.01)}
    signals = strategy.generate_signals(snapshot(low), {})
    assert signals == []
    assert any(r["reason"] == "edge_below_cost" for r in strategy.last_rejections)


def test_momentum_v2_daily_cap_and_cooldown():
    strategy = MomentumDailyV2()
    features = {f"{i:06d}.SZ": feat(pct_chg=10 - i * 0.1) for i in range(40)}
    day1 = strategy.generate_signals(snapshot(features), {})
    assert 0 < len(day1) <= 3
    codes = [s.ts_code for s in day1]
    day2 = strategy.generate_signals(
        MarketSnapshot(as_of="2026-01-06T14:30:00", trade_date="20260106",
                       source="fake", adjustment="none", is_intraday=True,
                       features=features,
                       index_state={"strategic_score": 70, "regime": "range", "data_complete": True}),
        {},
    )
    assert not set(codes) & {s.ts_code for s in day2}


def test_momentum_v2_t_plus_one_and_next_day_exit():
    strategy = MomentumDailyV2()
    position = Position(
        position_id="p1", strategy_id="momentum-daily-v2",
        sleeve_id="momentum-daily-v2", ts_code="000001.SZ", qty=100,
        entry_price=10.0, entry_date="20260105", stop_price=9.8,
    )
    same = strategy.review_position(position, snapshot({"000001.SZ": feat(close=10.1)}))
    assert same.action is SignalAction.HOLD and same.reason == "T+1"
    next_day = MarketSnapshot(
        as_of="2026-01-06T14:30:00", trade_date="20260106",
        source="fake", adjustment="none", is_intraday=True,
        features={"000001.SZ": feat(close=10.1)},
    )
    review = strategy.review_position(position, next_day)
    assert review.action is SignalAction.SELL
    assert review.reason == "NEXT_DAY_EXIT"


def test_trend_v2_requires_relative_strength():
    strategy = TrendPullbackV2()
    weak = {"000001.SZ": feat(ret_20d=-5.0, rsi6=35.0, vol_ratio=1.0, open=10.0)}
    assert strategy.generate_signals(snapshot(weak), {}) == []
    strong = {"000001.SZ": feat(ret_20d=10.0, rsi6=35.0, vol_ratio=1.0, open=10.0)}
    assert len(strategy.generate_signals(snapshot(strong), {})) == 1


def test_oversold_v2_rsi_exit_and_metadata():
    strategy = OversoldReversalV2()
    assert strategy.metadata.version == "2.0.0"
    position = Position(
        position_id="p1", strategy_id="oversold-reversal-v2",
        sleeve_id="oversold-v2", ts_code="000001.SZ", qty=100,
        entry_price=9.8, entry_date="20260102", stop_price=9.5,
        highest_price=10.0,
    )
    review = strategy.review_position(
        position,
        snapshot({"000001.SZ": feat(close=10.1, ma5=10.5, ma10=10.8, rsi2=70)}),
    )
    assert review.action is SignalAction.SELL
    assert review.reason == "TARGET_RSI2"


def test_v1_disabled_v2_enabled_manifest():
    from dss.strategies.momentum import MomentumDailyStrategy

    registry = StrategyRegistry()
    registry.register_from_manifest(MomentumDailyStrategy(), StrategyManifest(
        strategy_id="momentum-daily-v1", version="1.0.0",
        class_path="dss.strategies.momentum:MomentumDailyStrategy",
        sleeve_id="momentum-daily", enabled=False,
    ))
    registry.register_from_manifest(MomentumDailyV2(), StrategyManifest(
        strategy_id="momentum-daily-v2", version="2.0.0",
        class_path="dss.strategies.momentum_v2:MomentumDailyV2",
        sleeve_id="momentum-daily-v2", enabled=True,
    ))
    assert [s.metadata.strategy_id for s in registry.enabled()] == ["momentum-daily-v2"]
