import numpy as np
import pandas as pd
import pytest

from dss.analysis_engine.market_regime import (
    MarketRegimeClassifier,
    RegimeInputs,
    breadth_from_daily,
    breadth_from_quotes,
    new_position_gate,
)


def inputs(**overrides):
    base = dict(
        index_close=4000.0,
        ma20=3900.0,
        ma60=3800.0,
        ma20_slope_pct=1.0,
        breadth_up_ratio=0.60,
        volatility_pct=1.5,
        index_change_pct=0.5,
    )
    base.update(overrides)
    return RegimeInputs(**base)


def test_uptrend():
    r = MarketRegimeClassifier().classify(inputs())
    assert r.regime == "uptrend"
    assert r.allow_new is True
    assert r.max_gross_exposure == 0.80


def test_range():
    r = MarketRegimeClassifier().classify(inputs(
        index_close=3950.0, ma20=3940.0, ma60=3900.0,
        ma20_slope_pct=0.1, breadth_up_ratio=0.50,
    ))
    assert r.regime == "range"
    assert r.allow_new is True
    assert r.max_gross_exposure == 0.50


def test_downtrend():
    r = MarketRegimeClassifier().classify(inputs(
        index_close=3700.0, ma20=3800.0, ma60=3900.0,
        ma20_slope_pct=-1.0, breadth_up_ratio=0.35,
    ))
    assert r.regime == "downtrend"
    assert r.allow_new is False
    assert r.max_gross_exposure == 0.20


def test_crisis_on_crash():
    r = MarketRegimeClassifier().classify(inputs(
        index_close=3500.0, ma20=3800.0, ma60=4000.0,
        ma20_slope_pct=-3.0, breadth_up_ratio=0.20,
        volatility_pct=5.0, index_change_pct=-4.0,
    ))
    assert r.regime == "crisis"
    assert r.allow_new is False
    assert r.max_gross_exposure == 0.10


def test_missing_data_fails_closed():
    r = MarketRegimeClassifier().classify(RegimeInputs(index_close=4000.0))
    assert r.regime == "crisis"
    assert r.allow_new is False
    assert r.data_complete is False


def test_classify_from_series():
    n = 80
    close = np.linspace(3500, 4000, n)
    df = pd.DataFrame({"trade_date": [f"2026{(i//28)+1:02d}{(i%28)+1:02d}" for i in range(n)], "close": close})
    r = MarketRegimeClassifier().classify_from_series(df, breadth_up_ratio=0.65, volatility_pct=1.2)
    assert r.regime in {"uptrend", "range"}
    assert r.data_complete is True


def test_breadth_from_daily():
    up = pd.DataFrame({"pct_chg": [1.0] * 60 + [-1.0] * 40})
    assert breadth_from_daily(up) == 0.6
    assert breadth_from_daily(pd.DataFrame({"pct_chg": [1.0] * 10})) is None
    assert breadth_from_daily(pd.DataFrame()) is None


def test_breadth_from_quotes_uses_today_prices():
    quotes = {
        "A": {"price": 10.0, "pre_close": 9.0},
        "B": {"price": 9.0, "pre_close": 10.0},
        "C": {"price": 11.0, "pre_close": 10.0},
        "D": {"price": 0, "pre_close": 10.0},
    }
    info = breadth_from_quotes(quotes, min_coverage=3)
    assert info["up_ratio"] == pytest.approx(2 / 3)
    assert info["coverage"] == 3
    assert info["source"] == "realtime"

    assert breadth_from_quotes({}, min_coverage=1)["up_ratio"] is None
    assert breadth_from_quotes(quotes, min_coverage=100)["up_ratio"] is None


def test_gate_blocks_low_market_score():
    uptrend = MarketRegimeClassifier().classify(inputs())
    assert new_position_gate(uptrend, 36.3)[0] is False
    assert new_position_gate(uptrend, 45.1)[0] is False
    assert new_position_gate(uptrend, 60.0)[0] is True


def test_gate_blocks_downtrend_even_with_high_score():
    downtrend = MarketRegimeClassifier().classify(inputs(
        index_close=3700.0, ma20=3800.0, ma60=3900.0,
        ma20_slope_pct=-1.0, breadth_up_ratio=0.35,
    ))
    assert new_position_gate(downtrend, 90.0)[0] is False
