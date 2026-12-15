from unittest.mock import Mock

import pandas as pd

from dss.data_layer.warehouse import Warehouse
from dss.ops.close_sync import sync_day

DAY = "20261214"


def test_late_data_rechecked_and_duplicate_sync_skipped(tmp_path):
    wh = Warehouse(tmp_path/"market.db")
    client = Mock()
    try:
        daily = pd.DataFrame({"trade_date": DAY, "ts_code": [str(i) for i in range(150)],
                              "pct_chg": 1., "close": 12.})
        client.daily_by_date.side_effect = [pd.DataFrame(), daily, daily]
        client.stock_basic.return_value = daily.assign(list_date="20200101")
        client.daily_basic_by_date.side_effect = [daily[:10], daily]
        client.index_daily.side_effect = lambda code, *a, **k: pd.DataFrame([
            dict(trade_date=DAY, ts_code=code, close=100.)])
        assert sync_day(wh, client, DAY)["status"] == "pending"
        assert sync_day(wh, client, DAY)["status"] == "pending"
        assert not wh.has("breadth", "trade_date", DAY)
        client.batch_ingest_daily.return_value = dict(stock_st=5, limit_list=0, adj_factor=150, moneyflow=150)
        assert sync_day(wh, client, DAY)["empty_auxiliary"] == ["limit_list"]
        client.batch_ingest_daily.return_value["limit_list"] = 43
        assert sync_day(wh, client, DAY)["pending_auxiliary"] == []
        assert client.daily_by_date.call_count == 3
        assert client.batch_ingest_daily.call_count == 2
        assert len(wh.read_df("index_daily")) == 2
    finally:
        wh.close()


def test_first_sync_rejects_matching_but_incomplete_markets(tmp_path):
    wh = Warehouse(tmp_path/"market.db")
    client = Mock()
    frame = pd.DataFrame(dict(trade_date=DAY, ts_code=[str(i) for i in range(5000)],
                              list_date="20200101", pct_chg=1., close=12.))
    client.stock_basic.return_value = frame
    client.daily_by_date.return_value = client.daily_basic_by_date.return_value = frame[:2000]
    try:
        assert sync_day(wh, client, DAY)["dataset"] == "daily coverage"
        assert not wh.has("breadth", "trade_date", DAY)
    finally:
        wh.close()


def test_same_size_different_symbols_cannot_reuse_close(tmp_path):
    wh = Warehouse(tmp_path/"market.db")
    client = Mock()
    daily = pd.DataFrame(dict(trade_date=DAY, ts_code=[str(i) for i in range(150)],
                              pct_chg=1., close=12.))
    try:
        wh.upsert_df("daily", daily, ("trade_date","ts_code"))
        wh.upsert_df("daily_basic", daily.replace({"ts_code":{"0":"other"}}), ("trade_date","ts_code"))
        wh.upsert_df("index_daily", pd.DataFrame(dict(trade_date=DAY, ts_code=["000001.SH","000300.SH"],
                                                       close=100)), ("trade_date","ts_code"))
        wh.upsert_df("breadth", pd.DataFrame([dict(trade_date=DAY, coverage=150, up_ratio=1.)]), ("trade_date",))
        client.daily_by_date.return_value = pd.DataFrame()
        assert sync_day(wh, client, DAY)["status"] == "pending"
        client.daily_by_date.assert_called_once_with(DAY, force=True)
    finally:
        wh.close()
