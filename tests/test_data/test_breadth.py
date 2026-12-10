import pandas as pd
import pytest

from dss.data_layer.breadth import breadth_from_daily, breadth_from_quotes, ema, is_breadth_thrust


def test_breadth_from_daily():
    df = pd.DataFrame({"pct_chg": [1.0] * 60 + [-1.0] * 40})
    assert breadth_from_daily(df) == 0.6
    assert breadth_from_daily(pd.DataFrame({"pct_chg": [1.0] * 10})) is None


def test_breadth_from_quotes():
    quotes = {
        "A": {"price": 10, "pre_close": 9},
        "B": {"price": 9, "pre_close": 10},
        "C": {"price": 11, "pre_close": 10},
    }
    assert breadth_from_quotes(quotes, min_coverage=3) == pytest.approx(2 / 3)
    assert breadth_from_quotes(quotes, min_coverage=10) is None


def test_breadth_thrust_definition():
    # 10 日 EMA 从 <0.40 升到 >0.615
    series = [0.30] * 12 + [0.80] * 12
    assert is_breadth_thrust(series, span=10, lookback=30) is True
    assert is_breadth_thrust([0.65] * 24, span=10, lookback=30) is False
    assert float(ema([0.2, 0.4], span=2).iloc[-1]) > 0.2
