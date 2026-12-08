from types import SimpleNamespace

import pandas as pd

from dss.decision_core.swing_screener import SwingScreener


def basic_df():
    return pd.DataFrame([
        {"ts_code": "000001.SZ", "name": "平安银行", "list_date": "20200101"},
        {"ts_code": "000002.SZ", "name": "ST测试", "list_date": "20200101"},
        {"ts_code": "000003.SZ", "name": "次新股", "list_date": "20261101"},
        {"ts_code": "000004.SZ", "name": "低价股", "list_date": "20200101"},
        {"ts_code": "000005.SZ", "name": "无成交额", "list_date": "20200101"},
        {"ts_code": "000006.SZ", "name": "无成交量", "list_date": "20200101"},
        {"ts_code": "000007.SZ", "name": "高流动性", "list_date": "20200101"},
        {"ts_code": "301001.SZ", "name": "创业板", "list_date": "20200101"},
        {"ts_code": "688001.SH", "name": "科创板", "list_date": "20200101"},
        {"ts_code": "830001.BJ", "name": "北交所", "list_date": "20200101"},
    ])


def quote(price=10.0, amount=100_000_000.0, volume=10000.0):
    return {
        "price": price,
        "amount": amount,
        "volume": volume,
        "pre_close": 9.8,
        "pct_chg": (price / 9.8 - 1) * 100,
    }


class FakeTushare:
    def __init__(self):
        self.batch_calls = 0
        self.realtime = {code: quote() for code in basic_df()["ts_code"]}
        self.realtime["000004.SZ"] = quote(price=4.0)
        self.realtime["000005.SZ"] = quote(amount=0.0)
        self.realtime["000006.SZ"] = quote(volume=0.0)
        self.realtime["000007.SZ"] = quote(amount=200_000_000.0)

    def stock_basic(self, list_status="L"):
        return basic_df()

    def get_st_set(self, trade_date=None):
        return {"000002.SZ"}

    def batch_fetch_realtime(self, codes):
        self.batch_calls += 1
        return {code: self.realtime[code] for code in codes if code in self.realtime}


def config():
    return SimpleNamespace(
        SWING_MIN_PRICE=5.0,
        SWING_MAX_PRICE=500.0,
        SWING_MIN_DAILY_AMOUNT=50_000_000.0,
        SWING_MIN_LIST_DAYS=365,
        EXCLUDE_MARKETS=["688", "300", "301", "8"],
    )


def test_hard_filters_and_board_exclusion():
    screener = SwingScreener(config(), FakeTushare())
    results = screener.screen(trade_date="20261127", limit=10)
    assert {r.ts_code for r in results} == {"000001.SZ", "000007.SZ"}

    funnel = screener.last_funnel
    assert funnel["data_ok"] is True
    assert funnel["qualified"] == 2
    assert funnel["returned"] == 2
    assert any(k.startswith("list_age") for k in funnel["excluded_reasons"])
    assert "流动性不足或缺数据" in funnel["excluded_reasons"]


def test_results_sorted_by_amount_then_limit():
    screener = SwingScreener(config(), FakeTushare())
    results = screener.screen(trade_date="20261127", limit=1)
    assert len(results) == 1
    assert results[0].ts_code == "000007.SZ"


def test_missing_amount_is_rejected():
    screener = SwingScreener(config(), FakeTushare())
    reason = screener._check_basic(pd.Series({"ts_code": "000005.SZ"}), quote(amount=0.0))
    assert reason is not None and "流动性" in reason


def test_new_listing_is_rejected():
    screener = SwingScreener(config(), FakeTushare())
    reason = screener._check_list_age("20261101", "20261127")
    assert reason is not None and "上市不足" in reason


def test_realtime_override_is_reused_without_refetch():
    fake = FakeTushare()
    screener = SwingScreener(config(), fake)
    results = screener.screen(
        trade_date="20261127", limit=10, realtime_override=fake.realtime,
    )
    assert {r.ts_code for r in results} == {"000001.SZ", "000007.SZ"}
    assert fake.batch_calls == 0
