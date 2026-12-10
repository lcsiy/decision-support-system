from dss.domain.models import MarketSnapshot, Position, SignalAction
from dss.strategies.reversal_lowliq import ReversalLowLiquidityStrategy


def feat(**overrides):
    base = dict(
        open=10.0, high=10.2, low=9.8, close=10.0, pct_chg=-1.0,
        vol_ratio=0.9, close_pos=0.4, ma5=10.2, ma10=10.3, ma20=10.5, ma60=10.0,
        atr14=0.3, rsi6=35.0, rsi2=20.0, bias20=-6.0, boll_lower=9.9,
        prev_high=10.1, high_20=11.0, swing_low_10=9.7, ret_20d=-12.0,
        total_mv=5e9, listed_days=500, amount_ma20=1.2e8,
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
        index_state={"regime": "range", "data_complete": True, **(state or {})},
    )


def test_reversal_selects_low_liquidity_losers_and_budget():
    features = {}
    for i in range(40):
        features[f"{i:06d}.SZ"] = feat(
            ret_20d=-5.0 - i * 0.2,
            amount_ma20=1.0e8 + i * 1e6,
        )
    strategy = ReversalLowLiquidityStrategy()
    signals = strategy.generate_signals(snapshot(features), {})
    assert 0 < len(signals) <= 3
    assert all(s.evidence["ret_20d"] < 0 for s in signals)


def test_reversal_rejects_crisis_and_limit_down():
    strategy = ReversalLowLiquidityStrategy()
    features = {"000001.SZ": feat()}
    assert strategy.generate_signals(snapshot(features, {"regime": "crisis"}), {}) == []
    limited = {"000001.SZ": feat(pct_chg=-9.9)}
    assert strategy.generate_signals(snapshot(limited), {}) == []


def test_reversal_time_stop_and_target():
    strategy = ReversalLowLiquidityStrategy()
    position = Position(
        position_id="p1", strategy_id="reversal-lowliq-v1",
        sleeve_id="reversal-lowliq", ts_code="000001.SZ", qty=100,
        entry_price=10.0, entry_date="20260102", stop_price=9.5,
    )
    time_stop = strategy.review_position(
        position, snapshot({"000001.SZ": feat(close=10.0)}, {"trading_days_held": 5}),
    )
    assert time_stop.reason == "TIME_STOP"
    target = strategy.review_position(
        position, snapshot({"000001.SZ": feat(close=10.4)}, {"trading_days_held": 2}),
    )
    assert target.reason == "TARGET_3PCT"
