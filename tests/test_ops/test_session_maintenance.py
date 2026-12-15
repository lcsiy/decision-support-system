from unittest.mock import Mock

import pandas as pd
import pytest

from dss.data_layer.warehouse import Warehouse
from dss.ops.close_sync import sync_calendar, refresh_symbols
from scripts.generate_ops_report import holding_days


def test_calendar_before_report_closes_weekend_gap_and_validates(tmp_path):
    wh = Warehouse(tmp_path/"market.db")
    client = Mock()
    try:
        dates = pd.date_range(end="20261215", periods=31)
        cal = pd.DataFrame(dict(cal_date=dates.strftime("%Y%m%d"), is_open=(dates.weekday < 5).astype(int)))
        wh.upsert_df("trade_cal", cal.iloc[:-1], ("cal_date",))
        assert holding_days(wh.path, "20261214", "20261215") is None
        client.trade_cal.return_value = cal.iloc[:-1]
        with pytest.raises(ValueError):
            sync_calendar(wh, client, "20261215")
        assert not wh.has("trade_cal", "cal_date", "20261215")
        client.trade_cal.return_value = cal
        assert sync_calendar(wh, client, "20261215")
        assert holding_days(wh.path, "20261214", "20261215") == 1
        assert holding_days(wh.path, "20261211", "20261215") == 2
        assert wh.read_df("trade_cal", "cal_date=?", ("20261213",)).iloc[0].is_open == 0
    finally:
        wh.close()


def test_retired_symbol_replaces_outdated_record_without_erasing_history(tmp_path):
    wh = Warehouse(tmp_path/"market.db")
    client = Mock()
    try:
        old = pd.DataFrame([dict(ts_code=s, list_date="20190101", delist_date=None)
                            for s in ("000001.SZ", "002717.SZ")])
        wh.upsert_df("stock_basic", old, ("ts_code",))
        client.stock_basic.side_effect = [old[:1], old[1:].assign(delist_date="20261214")]
        refresh_symbols(wh, client)
        assert wh.conn.execute("SELECT delist_date FROM stock_basic WHERE ts_code='002717.SZ'").fetchone()[0] == "20261214"
        assert len(wh.read_df("stock_basic")) == 2
        assert all(c.kwargs["force"] for c in client.stock_basic.call_args_list)
        client.stock_basic.side_effect = [old, pd.DataFrame()]
        with pytest.raises(ValueError):
            refresh_symbols(wh, client)
        assert wh.conn.execute("SELECT delist_date FROM stock_basic WHERE ts_code='002717.SZ'").fetchone()[0] == "20261214"
    finally:
        wh.close()


def test_report_refreshes_missing_date_before_close_is_ready(tmp_path, monkeypatch):
    from scripts import generate_ops_report as ops
    monkeypatch.setattr(ops.Config, "DATA_DIR", tmp_path)
    client = Mock()
    monkeypatch.setattr(ops, "TushareBatchClient", lambda warehouse: client)
    dates = pd.date_range(end="20261215", periods=31)
    client.trade_cal.return_value = pd.DataFrame(dict(
        cal_date=dates.strftime("%Y%m%d"), is_open=(dates.weekday < 5).astype(int)))
    assert ops.is_trading_day("20261215") is None
    assert ops.is_trading_day("20261215", refresh=True)
    assert ops.holding_days(tmp_path/"warehouse/market.db", "20261214", "20261215") == 1
    assert not ops.is_trading_day("20261212", refresh=True)
    client.trade_cal.assert_called_once()
