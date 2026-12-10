import pandas as pd
import pytest

from dss.adapters.warehouse_market_data import WarehouseMarketDataAdapter
from dss.data_layer.data_status import DataUnavailable
from dss.data_layer.warehouse import Warehouse


def seed(wh, n_codes=10, n_days=10):
    rows = []
    for d in range(1, n_days + 1):
        for c in range(n_codes):
            rows.append({
                "trade_date": f"202601{d:02d}",
                "ts_code": f"{c:06d}.SZ",
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                "vol": 10000, "amount": 100000.0, "pct_chg": 1.0,
            })
    wh.upsert_df("daily", pd.DataFrame(rows), ("trade_date", "ts_code"))


def test_backtest_reads_local_only(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    seed(wh)
    adapter = WarehouseMarketDataAdapter(wh)
    bars = adapter.daily_history("000003.SZ", "20260101", "20260110")
    assert len(bars) == 10
    assert all(b.source == "warehouse" for b in bars)
    snap = adapter.snapshot("20260105", "2026-01-05T14:30:00")
    assert len(snap.bars) == 10


def test_warehouse_adapter_realtime_fails_closed(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    seed(wh)
    adapter = WarehouseMarketDataAdapter(wh)
    with pytest.raises(DataUnavailable):
        adapter.realtime_quotes(["000001.SZ"])
    with pytest.raises(DataUnavailable):
        adapter.realtime_breadth("20260105")
