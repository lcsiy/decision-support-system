import pytest

from dss.domain.models import MarketSnapshot, Position, SignalAction
from dss.strategies.oversold_reversal import OversoldReversalStrategy


def feat(**overrides):
    base = dict(
        open=9.7, high=10.0, low=9.5, close=9.9, pct_chg=-3.0,
        vol_ratio=2.0, close_pos=0.4, ma5=10.5, ma10=10.8, ma20=11.0, ma60=10.5,
        atr14=0.2, rsi6=20.0, rsi2=5.0, bias20=-10.0, boll_lower=10.0,
        prev_high=9.7, high_20=12.0, swing_low_10=9.4,
        total_mv=1e10, listed_days=500, amount_ma20=2e8,
        is_st=False, suspended=False, is_limit_up=False, is_one_word=False,
        in_earnings_window=False, in_unlock_window=False, data_gap="", stale=False,
    )
    base.update(overrides)
    return base


def snapshot(features, state=None):
    return MarketSnapshot(
        as_of="2026-01-05T14:30:00", trade_date="20260105",
        source="fake", adjustment="none", is_intraday=True,
        features=features,
        index_state={"breadth_today": 0.15, "limit_down_count": 80,
                     "limit_down_avg20": 20, **(state or {})},
    )


def test_oversold_setup_requires_panic_and_confirmation():
    strategy = OversoldReversalStrategy()
    confirmed = {"000001.SZ": feat(close=9.9, prev_high=9.7)}
    signals = strategy.generate_signals(snapshot(confirmed), {})
    assert len(signals) == 1
    assert signals[0].sleeve_id == "oversold"
    assert signals[0].stop_price == pytest.approx(9.5)
    assert signals[0].target_price == pytest.approx(10.5)

    no_panic = strategy.generate_signals(
        snapshot(confirmed, state={"breadth_today": 0.5, "limit_down_count": 1}),
        {},
    )
    assert no_panic == []

    no_confirm = strategy.generate_signals(
        snapshot({"000001.SZ": feat(close=9.5, prev_high=10.2, open=9.8, low=9.3)}),
        {},
    )
    assert no_confirm == []


def test_oversold_crisis_blocks_and_no_volume_blocks():
    strategy = OversoldReversalStrategy()
    features = {"000001.SZ": feat(close=9.9, prev_high=9.7)}
    assert strategy.generate_signals(snapshot(features, state={"regime": "crisis"}), {}) == []
    quiet = {"000001.SZ": feat(close=9.9, prev_high=9.7, vol_ratio=1.0)}
    assert strategy.generate_signals(snapshot(quiet), {}) == []


def test_oversold_review_targets_ma5_and_time_stop():
    strategy = OversoldReversalStrategy()
    position = Position(
        position_id="p1", strategy_id=strategy.metadata.strategy_id,
        sleeve_id="oversold", ts_code="000001.SZ", qty=100,
        entry_price=9.8, entry_date="20260102", stop_price=9.5,
        highest_price=10.6,
    )
    target = strategy.review_position(
        position, snapshot({"000001.SZ": feat(close=10.6, ma5=10.5, ma10=10.8)}),
    )
    assert target.action is SignalAction.SELL
    assert target.reason == "TARGET_MA5"

    time_stop = strategy.review_position(
        position,
        snapshot({"000001.SZ": feat(close=10.0, ma5=10.5, ma10=10.8)},
                 state={"trading_days_held": 5}),
    )
    assert time_stop.reason == "TIME_STOP"

    stopped = strategy.review_position(
        position, snapshot({"000001.SZ": feat(close=9.4, ma5=10.5, ma10=10.8)}),
    )
    assert stopped.reason == "STOP_LOSS"
