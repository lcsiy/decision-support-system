import numpy as np
import pandas as pd
import pytest

from dss.analysis_engine.features import compute_features
from dss.data_layer.data_status import DataUnavailable


def make_df(days=60):
    dates = pd.date_range(end="2026-11-27", periods=days, freq="B").strftime("%Y%m%d")
    rows = []
    for i, d in enumerate(dates):
        for j, code in enumerate(["000001.SZ", "000002.SZ"]):
            base = 10 + j * 5
            close = base * (1 + 0.002 * i + 0.01 * np.sin(i / 5 + j))
            rows.append({
                "trade_date": d, "ts_code": code,
                "open": close * 0.995, "high": close * 1.01,
                "low": close * 0.99, "close": close,
                "vol": 100000 + i * 1000, "amount": 1e8 + i * 1e6,
                "total_mv": 1e10 + j * 1e9,
                "is_st": False, "suspended": False,
                "list_date": "20200101",
            })
    return pd.DataFrame(rows)


def test_compute_features_latest_and_no_future():
    df = make_df()
    features = compute_features(df, "20261127")
    assert set(features) == {"000001.SZ", "000002.SZ"}
    f = features["000001.SZ"]
    assert f["trade_date"] == "20261127"
    assert f["stale"] is False
    assert f["ma5"] and f["ma20"] and f["atr14"] and f["rsi6"] is not None
    assert 0 <= f["close_pos"] <= 1
    assert f["vol_ratio"] is not None

    future = pd.concat([df, pd.DataFrame([{
        **df.iloc[-1].to_dict(), "trade_date": "20261130", "close": 999.0,
    }])], ignore_index=True)
    with_future = compute_features(future, "20261127")
    assert with_future["000001.SZ"]["close"] != 999.0


def test_feature_panel_matches_single_day_features():
    from dss.analysis_engine.features import compute_feature_panel, row_to_features

    df = make_df()
    panel = compute_feature_panel(df)
    latest = panel[panel["trade_date"] == "20261127"].set_index("ts_code")
    single = compute_features(df, "20261127")
    for code in ("000001.SZ", "000002.SZ"):
        f = row_to_features(latest.loc[code])
        for key in ("ma5", "ma20", "atr14", "rsi6", "close_pos", "swing_low_10"):
            assert f[key] == pytest.approx(single[code][key], rel=1e-9, abs=1e-9)
    assert panel["is_limit_up"].any() is False or panel["is_limit_up"].dtype == bool


def test_compute_features_stale_and_missing():
    df = make_df()
    stale = compute_features(df, "20261128")
    assert stale["000001.SZ"]["stale"] is True

    with pytest.raises(DataUnavailable):
        compute_features(pd.DataFrame(), "20261127")
    with pytest.raises(DataUnavailable):
        compute_features(df.drop(columns=["close"]), "20261127")
