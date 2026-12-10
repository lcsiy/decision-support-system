from datetime import datetime

import pytest

from dss.data_layer.market_rules import board_limit_pct, can_buy, can_sell, limit_status, price_limits
from dss.data_layer.session_guard import SessionError, is_trading_session, require_trading_session
from dss.data_layer.trading_calendar import TradeCalendar


def test_board_limits():
    assert board_limit_pct("000001.SZ") == 0.10
    assert board_limit_pct("301001.SZ") == 0.20
    assert board_limit_pct("688001.SH") == 0.20
    assert board_limit_pct("830001.BJ") == 0.30
    assert board_limit_pct("000002.SZ", "ST测试") == 0.05


def test_limit_status_and_tradability():
    up, down = price_limits(10.0, "000001.SZ")
    assert up == 11.0 and down == 9.0
    assert limit_status(11.0, 10.0, "000001.SZ") == "limit_up"
    assert limit_status(9.0, 10.0, "000001.SZ") == "limit_down"
    assert limit_status(10.5, 10.0, "000001.SZ") is None

    ok, reason = can_buy(11.0, 10.0, "000001.SZ")
    assert ok is False and "涨停" in reason
    ok, reason = can_sell(9.0, 10.0, "000001.SZ")
    assert ok is False and "跌停" in reason
    assert can_buy(10.5, 10.0, "000001.SZ")[0] is True
    assert can_sell(10.5, 10.0, "000001.SZ")[0] is True


def test_20pct_board_limit():
    up, down = price_limits(10.0, "301001.SZ")
    assert up == 12.0 and down == 8.0
    assert limit_status(10.8, 10.0, "301001.SZ") is None
    assert limit_status(12.0, 10.0, "301001.SZ") == "limit_up"


def test_session_guard():
    cal = TradeCalendar(days={"20261008": True, "20261009": False})
    assert is_trading_session(datetime(2026, 10, 8, 14, 30), cal)[0] is True
    assert is_trading_session(datetime(2026, 10, 8, 16, 0), cal)[0] is False
    assert is_trading_session(datetime(2026, 10, 9, 14, 30), cal)[0] is False  # 节假日
    assert is_trading_session(datetime(2026, 10, 10, 14, 30), cal)[0] is False  # 周六
    with pytest.raises(SessionError):
        require_trading_session(datetime(2026, 10, 8, 16, 0), cal)
