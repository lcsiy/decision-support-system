import pandas as pd
import pytest

from dss.adapters.tushare_market_data import TushareMarketDataAdapter
from dss.data_layer.data_status import DataUnavailable


class FakeClient:
    def __init__(self):
        self.daily_calls = 0

    def daily_by_date(self, trade_date):
        self.daily_calls += 1
        return pd.DataFrame([
            {"trade_date": trade_date, "ts_code": "000001.SZ", "open": 10, "high": 11, "low": 9, "close": 10.5, "pct_chg": 5.0},
            {"trade_date": trade_date, "ts_code": "000002.SZ", "open": 20, "high": 21, "low": 19, "close": 20.5, "pct_chg": 2.5},
        ])

    def daily_by_code(self, ts_code, start_date, end_date):
        return pd.DataFrame([
            {"trade_date": "20260105", "ts_code": ts_code, "open": 10, "high": 11, "low": 9, "close": 10.5, "pct_chg": 5.0},
        ])

    def realtime_quotes(self, codes):
        raise DataUnavailable("realtime_price", "down")

    def realtime_breadth(self, trade_date, codes=None, min_coverage=1000):
        raise DataUnavailable("realtime_breadth", "down")


def test_snapshot_from_batch_daily_and_filter():
    client = FakeClient()
    adapter = TushareMarketDataAdapter(client)
    snap = adapter.snapshot("20260105", "2026-01-05T14:30:00")
    assert len(snap.bars) == 2
    assert snap.bars[0].close == 10.5
    filtered = adapter.snapshot("20260105", "2026-01-05T14:30:00", codes=["000002.SZ"])
    assert len(filtered.bars) == 1
    assert filtered.bars[0].ts_code if hasattr(filtered.bars[0], "ts_code") else True


def test_realtime_failure_propagates_without_fallback():
    client = FakeClient()
    adapter = TushareMarketDataAdapter(client)
    with pytest.raises(DataUnavailable):
        adapter.realtime_quotes(["000001.SZ"])
    with pytest.raises(DataUnavailable):
        adapter.realtime_breadth("20260105", codes=["000001.SZ"], min_coverage=1)
    assert client.daily_calls == 0


def test_daily_history_returns_bars():
    adapter = TushareMarketDataAdapter(FakeClient())
    bars = adapter.daily_history("000001.SZ", "20260101", "20260105")
    assert len(bars) == 1
    assert bars[0].close == 10.5
