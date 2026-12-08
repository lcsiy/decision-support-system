import pytest

from dss.domain.models import MarketSnapshot, Position, SignalAction
from dss.strategies.momentum import MomentumDailyStrategy
from dss.strategies.trend_pullback import TrendPullbackStrategy


def feat(**overrides):
    base = dict(
        open=10.0, high=10.5, low=9.8, close=10.2, pct_chg=5.0,
        vol_ratio=1.8, close_pos=0.8, ma5=10.1, ma10=10.0, ma20=9.8, ma60=9.5,
        atr14=0.2, rsi6=50.0, rsi2=50.0, bias20=0.0, boll_lower=9.0,
        prev_high=10.0, high_20=11.0, swing_low_10=9.5,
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
        bars=(), features=features,
        index_state={"strategic_score": strategic, **(state or {})},
    )


def test_momentum_universe_excludes_st_board_limit_and_illiquid():
    features = {
        "000001.SZ": feat(pct_chg=5.0),
        "000002.SZ": feat(pct_chg=4.0),
        "000003.SZ": feat(pct_chg=9.9, is_limit_up=True),
        "000004.SZ": feat(is_st=True),
        "688001.SH": feat(pct_chg=8.0),
        "301001.SZ": feat(pct_chg=8.0),
        "000005.SZ": feat(amount_ma20=1e6),
    }
    strategy = MomentumDailyStrategy()
    universe = strategy.build_universe(snapshot(features), {})
    assert "000003.SZ" not in universe
    assert "000004.SZ" not in universe
    assert "688001.SH" not in universe
    assert "301001.SZ" not in universe
    assert "000005.SZ" not in universe
    assert "000001.SZ" in universe
    assert strategy.last_funnel["top"] == 1


def test_disclosure_calendar_gap_falls_back_to_ann_date_pm1():
    from dss.strategies.common import common_eligible

    gap = feat(data_gap="disclosure_calendar_empty", earnings_ann_date="20260105")
    assert common_eligible("000001.SZ", gap, as_of="20260105") == (False, "event_window_fallback")
    far = feat(data_gap="disclosure_calendar_empty", earnings_ann_date="20251201")
    assert common_eligible("000001.SZ", far, as_of="20260105") == (True, "data_gap_fallback")
    unknown = feat(data_gap="disclosure_calendar_empty", earnings_ann_date="")
    assert common_eligible("000001.SZ", unknown, as_of="20260105") == (False, "data_gap_no_ann_date")


def test_momentum_signal_requires_strategic_score_and_filters():
    features = {"000001.SZ": feat(pct_chg=5.0)}
    strategy = MomentumDailyStrategy()
    assert strategy.generate_signals(snapshot(features, strategic=30), {}) == []

    signals = strategy.generate_signals(snapshot(features, strategic=70), {})
    assert len(signals) == 1
    sig = signals[0]
    assert sig.action is SignalAction.BUY
    assert sig.stop_price == 10.0
    assert sig.target_price == 10.5
    assert sig.evidence["first_day_stop_disabled"] is True

    weak_volume = {"000001.SZ": feat(pct_chg=5.0, vol_ratio=1.2)}
    assert strategy.generate_signals(snapshot(weak_volume), {}) == []


def test_momentum_review_t_plus_one_and_next_day_exit():
    strategy = MomentumDailyStrategy()
    position = Position(
        position_id="p1", strategy_id=strategy.metadata.strategy_id,
        sleeve_id="momentum-daily", ts_code="000001.SZ", qty=100,
        entry_price=10.0, entry_date="20260105", stop_price=9.8,
    )
    same_day = strategy.review_position(position, snapshot({"000001.SZ": feat(close=10.1)}))
    assert same_day.action is SignalAction.HOLD
    assert same_day.reason == "T+1"

    next_day_snap = MarketSnapshot(
        as_of="2026-01-06T14:30:00", trade_date="20260106",
        source="fake", adjustment="none", is_intraday=True,
        features={"000001.SZ": feat(close=10.1)},
    )
    review = strategy.review_position(position, next_day_snap)
    assert review.action is SignalAction.SELL
    assert review.reason == "NEXT_DAY_EXIT"

    stopped = strategy.review_position(
        position, MarketSnapshot(
            as_of="2026-01-06T14:30:00", trade_date="20260106",
            source="fake", adjustment="none", is_intraday=True,
            features={"000001.SZ": feat(close=9.7)},
        ),
    )
    assert stopped.reason == "STOP_LOSS"


def test_trend_pullback_signal_and_time_stop():
    features = {"000001.SZ": feat(
        close=10.2, open=10.0, ma5=10.1, ma10=10.0, ma20=10.0, ma60=9.5,
        rsi6=35.0, vol_ratio=1.0, swing_low_10=9.5, atr14=0.2,
    )}
    strategy = TrendPullbackStrategy()
    signals = strategy.generate_signals(snapshot(features), {})
    assert len(signals) == 1
    assert signals[0].stop_price == pytest.approx(9.9)
    assert signals[0].target_price == pytest.approx(10.8)

    position = Position(
        position_id="p1", strategy_id=strategy.metadata.strategy_id,
        sleeve_id="trend-pullback", ts_code="000001.SZ", qty=100,
        entry_price=10.0, entry_date="20260102", stop_price=9.9,
        highest_price=10.4,
    )
    review = strategy.review_position(
        position,
        snapshot({"000001.SZ": feat(close=10.3, ma10=9.9)},
                 state={"trading_days_held": 10}),
    )
    assert review.action is SignalAction.SELL
    assert review.reason == "TIME_STOP"


def test_trend_pullback_rejects_downtrend_and_hot_rsi():
    features = {"000001.SZ": feat(ma20=9.0, ma60=9.5)}
    assert TrendPullbackStrategy().generate_signals(snapshot(features), {}) == []
    features = {"000001.SZ": feat(rsi6=70.0)}
    assert TrendPullbackStrategy().generate_signals(snapshot(features), {}) == []
