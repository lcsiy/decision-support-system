from collections import Counter

import pandas as pd
import pytest

from dss.data_layer.batch_client import ApiConfig, TushareBatchClient
from dss.data_layer.data_status import DataUnavailable, PermissionMissing
from dss.data_layer.warehouse import Warehouse


class FakePro:
    def __init__(self, n=1200):
        self.n = n
        self.calls = Counter()
        self.fail_daily = None

    def _daily_frame(self, trade_date):
        return pd.DataFrame([
            {
                "trade_date": trade_date,
                "ts_code": f"{i:06d}.SZ",
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                "pre_close": 10.0, "pct_chg": 2.0 if i % 3 else -1.0,
                "vol": 10000, "amount": 100000.0,
            }
            for i in range(self.n)
        ])

    def daily(self, trade_date=None, ts_code=None, start_date=None, end_date=None, **kwargs):
        self.calls["daily"] += 1
        if self.fail_daily:
            raise RuntimeError(self.fail_daily)
        if ts_code:
            return pd.DataFrame([{
                "trade_date": start_date or end_date or "20260105",
                "ts_code": ts_code,
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                "pre_close": 10.0, "pct_chg": 2.0, "vol": 10000, "amount": 100000.0,
            }])
        return self._daily_frame(trade_date)

    def daily_basic(self, trade_date):
        self.calls["daily_basic"] += 1
        return pd.DataFrame([
            {"trade_date": trade_date, "ts_code": f"{i:06d}.SZ", "total_mv": 1e9, "circ_mv": 8e8}
            for i in range(self.n)
        ])

    def adj_factor(self, trade_date):
        self.calls["adj_factor"] += 1
        return pd.DataFrame([
            {"trade_date": trade_date, "ts_code": f"{i:06d}.SZ", "adj_factor": 1.0}
            for i in range(self.n)
        ])

    def moneyflow(self, trade_date):
        self.calls["moneyflow"] += 1
        return pd.DataFrame([
            {"trade_date": trade_date, "ts_code": f"{i:06d}.SZ", "buy_lg_amount": 1.0}
            for i in range(self.n)
        ])

    def limit_list_d(self, trade_date):
        self.calls["limit_list_d"] += 1
        return pd.DataFrame(columns=["trade_date", "ts_code", "limit"])

    def suspend_d(self, trade_date):
        self.calls["suspend_d"] += 1
        return pd.DataFrame(columns=["trade_date", "ts_code"])

    def stock_st(self, trade_date):
        self.calls["stock_st"] += 1
        return pd.DataFrame(columns=["trade_date", "ts_code", "name"])

    def stock_basic(self, list_status="L", fields=""):
        self.calls["stock_basic"] += 1
        return pd.DataFrame([
            {"ts_code": f"{i:06d}.SZ", "name": f"S{i}", "industry": "测试", "list_date": "20200101"}
            for i in range(self.n)
        ])

    def trade_cal(self, exchange="SSE", start_date="", end_date=""):
        self.calls["trade_cal"] += 1
        return pd.DataFrame([
            {"cal_date": "20260105", "is_open": 1},
            {"cal_date": "20260106", "is_open": 1},
            {"cal_date": "20260107", "is_open": 0},
        ])


class FakeRealtime:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def __call__(self, codes):
        self.calls += 1
        if self.fail:
            return pd.DataFrame()
        return pd.DataFrame([
            {"code": str(code), "price": 11.0 if i % 3 else 9.0, "pre_close": 10.0}
            for i, code in enumerate(codes)
        ])


def make_client(tmp_path, realtime=None, configs=None):
    fake = FakePro()
    wh = Warehouse(tmp_path / "market.db")
    client = TushareBatchClient(
        pro=fake,
        warehouse=wh,
        cache_dir=tmp_path / "cache",
        configs=configs or {},
        realtime_quote_fn=realtime or FakeRealtime(),
    )
    return client, fake, wh


def test_daily_batch_is_cached(tmp_path):
    client, fake, wh = make_client(tmp_path)
    a = client.daily_by_date("20260105")
    b = client.daily_by_date("20260105")
    assert len(a) == 1200
    assert len(b) == 1200
    assert fake.calls["daily"] == 1


def test_batch_ingest_one_call_per_dataset(tmp_path):
    client, fake, wh = make_client(tmp_path)
    counts = client.batch_ingest_daily("20260105")
    assert counts["daily"] == 1200
    assert fake.calls["daily"] == 1
    assert fake.calls["daily_basic"] == 1
    assert fake.calls["adj_factor"] == 1
    assert fake.calls["moneyflow"] == 1
    assert wh.read_df("daily", "trade_date = ?", ("20260105",)).shape[0] == 1200


def test_realtime_failure_does_not_fallback(tmp_path):
    rt = FakeRealtime(fail=True)
    client, fake, wh = make_client(tmp_path, realtime=rt)
    with pytest.raises(DataUnavailable):
        client.realtime_quotes(["000001.SZ"])
    with pytest.raises(DataUnavailable):
        client.realtime_breadth("20260105", codes=["000001.SZ"], min_coverage=1)
    assert fake.calls["daily"] == 0


def test_realtime_breadth_uses_today_quotes(tmp_path):
    rt = FakeRealtime()
    client, fake, wh = make_client(tmp_path, realtime=rt)
    ratio, status = client.realtime_breadth("20260105", codes=None, min_coverage=1000)
    assert ratio == pytest.approx(2 / 3, abs=0.01)
    assert status.source == "realtime"
    assert status.as_of == "20260105"
    assert status.fallback_allowed is False
    assert status.coverage == 1200


def test_permission_error_not_retried(tmp_path):
    client, fake, wh = make_client(tmp_path)
    fake.fail_daily = "没有权限"
    with pytest.raises(PermissionMissing):
        client.daily_by_date("20260105")
    assert fake.calls["daily"] == 1


def test_transient_error_retried(tmp_path):
    client, fake, wh = make_client(
        tmp_path, configs={"daily": ApiConfig(1000, 0.0, 1, 0.0)}
    )
    fake.fail_daily = "超时"
    with pytest.raises(DataUnavailable):
        client.daily_by_date("20260105")
    assert fake.calls["daily"] == 2


def test_realtime_quotes_chunked_not_per_stock(tmp_path):
    rt = FakeRealtime()
    client, fake, wh = make_client(tmp_path, realtime=rt)
    codes = [f"{i:06d}.SZ" for i in range(1200)]
    quotes = client.realtime_quotes(codes)
    assert len(quotes) == 1200
    assert rt.calls == 3
    assert client.realtime_batch_size == 500


def test_backtest_10_stocks_10_days_uses_10_range_calls(tmp_path):
    client, fake, wh = make_client(tmp_path)
    codes = [f"{i:06d}.SZ" for i in range(10)]
    for code in codes:
        client.daily_by_code(code, "20260101", "20260110")
        client.daily_by_code(code, "20260101", "20260110")
    assert fake.calls["daily"] == 10


def test_stk_mins_rejects_full_market(tmp_path):
    client, fake, wh = make_client(tmp_path)
    with pytest.raises(ValueError):
        client.stk_mins_for_codes([f"{i:06d}.SZ" for i in range(51)], "1min", "20260105", "20260105")


def test_precompute_breadth_writes_and_resumes(tmp_path):
    client, fake, wh = make_client(tmp_path)
    result = client.precompute_breadth("20260105", "20260106")
    assert result["done"] == 2
    assert result["skipped"] == 0
    again = client.precompute_breadth("20260105", "20260106")
    assert again["done"] == 0
    assert again["skipped"] == 2
    breadth = wh.read_df("breadth")
    assert len(breadth) == 2
