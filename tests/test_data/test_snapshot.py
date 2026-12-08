import pandas as pd
import pytest

from dss.data_layer.snapshot import SnapshotError, build_snapshot


def daily_df():
    return pd.DataFrame([
        {"trade_date": "2026-01-02", "open": 9.8, "high": 10.1, "low": 9.7, "close": 10.0, "vol": 100, "amount": 1000, "pct_chg": 1.0},
        {"trade_date": "2026-01-05", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1, "vol": 120, "amount": 1200, "pct_chg": 1.0},
    ])


def test_snapshot_without_realtime_keeps_t_minus_1():
    snap = build_snapshot(daily_df(), as_of="2026-01-06T14:30:00", trade_date="2026-01-06")
    assert snap.latest.trade_date == "2026-01-05"
    assert snap.has_synthetic_today is False
    assert snap.source == "daily"


def test_snapshot_with_realtime_appends_synthetic_today():
    quote = {
        "trade_date": "2026-01-06",
        "price": 11.0,
        "open": 10.5,
        "high": 11.2,
        "low": 10.4,
        "pre_close": 10.1,
        "volume": 5000,
        "amount": 55000,
    }
    snap = build_snapshot(
        daily_df(), as_of="2026-01-06T14:30:00", trade_date="2026-01-06",
        realtime_quote=quote, is_intraday=True,
    )
    assert snap.latest.trade_date == "2026-01-06"
    assert snap.latest.close == 11.0
    assert snap.latest.is_synthetic is True
    assert snap.latest.source == "realtime"
    assert snap.latest.pct_chg == pytest.approx(8.9109, rel=1e-3)
    assert snap.has_synthetic_today is True
    assert snap.source == "realtime"


def test_snapshot_replaces_existing_today_bar():
    df = pd.concat([daily_df(), pd.DataFrame([{
        "trade_date": "2026-01-06", "open": 10.5, "high": 10.6, "low": 10.4, "close": 10.5,
        "vol": 10, "amount": 100, "pct_chg": 4.0,
    }])], ignore_index=True)
    quote = {"trade_date": "2026-01-06", "price": 11.0, "open": 10.5, "high": 11.2, "low": 10.4, "pre_close": 10.1}
    snap = build_snapshot(df, "2026-01-06T14:30:00", "2026-01-06", quote, is_intraday=True)
    todays = [b for b in snap.bars if b.trade_date == "2026-01-06"]
    assert len(todays) == 1
    assert todays[0].close == 11.0
    assert todays[0].is_synthetic is True


def test_snapshot_rejects_duplicate_dates():
    df = pd.concat([daily_df(), daily_df().tail(1)], ignore_index=True)
    with pytest.raises(SnapshotError):
        build_snapshot(df, "2026-01-06T14:30:00", "2026-01-06")


def test_snapshot_rejects_quote_date_mismatch():
    quote = {"trade_date": "2026-01-05", "price": 11.0}
    with pytest.raises(SnapshotError):
        build_snapshot(daily_df(), "2026-01-06T14:30:00", "2026-01-06", quote, is_intraday=True)
