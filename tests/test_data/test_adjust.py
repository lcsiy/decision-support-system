import pandas as pd
import pytest

from dss.data_layer.adjust import AdjustError, apply_hfq, apply_qfq, check_price_continuity


def split_df():
    # 2:1 拆股：1/2 收 100，1/5 收 50
    return pd.DataFrame([
        {"trade_date": "2026-01-02", "open": 100, "high": 101, "low": 99, "close": 100, "vol": 1000},
        {"trade_date": "2026-01-05", "open": 50, "high": 51, "low": 49, "close": 50, "vol": 2000},
        {"trade_date": "2026-01-06", "open": 51, "high": 52, "low": 50, "close": 52, "vol": 1500},
    ])


def factors():
    return pd.DataFrame([
        {"trade_date": "2026-01-02", "adj_factor": 1.0},
        {"trade_date": "2026-01-05", "adj_factor": 2.0},
        {"trade_date": "2026-01-06", "adj_factor": 2.0},
    ])


def test_qfq_removes_split_gap():
    raw = split_df()
    qfq = apply_qfq(raw, factors())
    assert qfq["close"].tolist() == pytest.approx([50.0, 50.0, 52.0])
    assert qfq["close_raw"].tolist() == [100.0, 50.0, 52.0]
    assert qfq["adjustment"].iloc[-1] == "qfq"


def test_raw_has_gap_but_qfq_does_not():
    raw = split_df()
    assert check_price_continuity(raw, max_gap=0.2)
    qfq = apply_qfq(raw, factors())
    assert check_price_continuity(qfq, max_gap=0.2) == []


def test_qfq_ma_is_continuous():
    qfq = apply_qfq(split_df(), factors())
    ma2 = qfq["close"].rolling(2).mean().tolist()
    assert ma2[1] == pytest.approx(50.0)
    assert ma2[2] == pytest.approx(51.0)


def test_hfq_multiplies_factor():
    hfq = apply_hfq(split_df(), factors())
    assert hfq["close"].tolist() == pytest.approx([100.0, 100.0, 104.0])
    assert hfq["adjustment"].iloc[-1] == "hfq"


def test_missing_factor_fails_closed():
    bad = factors().query("trade_date != '2026-01-05'")
    with pytest.raises(AdjustError):
        apply_qfq(split_df(), bad)
