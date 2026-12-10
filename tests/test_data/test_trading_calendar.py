import pytest

from dss.data_layer.trading_calendar import CalendarError, TradeCalendar, normalize_date


def calendar():
    # 9/30 开市，10/1-10/7 国庆休市，10/8-10/9 开市，10/10-10/11 周末
    days = {
        "20260930": True,
        "20261001": False,
        "20261002": False,
        "20261003": False,
        "20261004": False,
        "20261005": False,
        "20261006": False,
        "20261007": False,
        "20261008": True,
        "20261009": True,
        "20261010": False,
        "20261011": False,
        "20261012": True,
    }
    return TradeCalendar(days=days)


def test_is_open_and_holiday():
    cal = calendar()
    assert cal.is_open("2026-09-30") is True
    assert cal.is_open("20261001") is False
    assert cal.is_open("20261008") is True


def test_unknown_date_is_closed():
    cal = calendar()
    assert cal.is_open("20261231") is False


def test_next_and_prev_open():
    cal = calendar()
    assert cal.next_open("20260930") == "20261008"
    assert cal.prev_open("20261008") == "20260930"


def test_trading_days_held_skips_holiday():
    cal = calendar()
    assert cal.trading_days_held("20260930", "20261009") == 2
    assert cal.trading_days_held("20261008", "20261008") == 0
    assert cal.trading_days_held("20261008", "20261012") == 2


def test_quote_date_validation():
    cal = calendar()
    assert cal.validate_quote_date("2026-10-08", "20261008") is True
    assert cal.validate_quote_date("20261009", "20261008") is False


def test_invalid_date_rejected():
    with pytest.raises(CalendarError):
        normalize_date("not-a-date")


def _weekday_calendar(start: str, end: str) -> TradeCalendar:
    from datetime import datetime, timedelta

    days = {}
    cursor = datetime.strptime(start, "%Y%m%d").date()
    stop = datetime.strptime(end, "%Y%m%d").date()
    while cursor <= stop:
        key = cursor.strftime("%Y%m%d")
        days[key] = cursor.weekday() < 5
        cursor += timedelta(days=1)
    return TradeCalendar(days=days)


def test_known_holding_periods_000429_605338():
    cal = _weekday_calendar("20260701", "20261130")
    # 000429: 7/23 买入 → 8/14 卖出，按含卖出日口径 = 16 个交易日
    assert cal.trading_days_held("20260723", "20260814") == 16
    # 605338: 11/5 买入 → 11/17 卖出，按不含卖出日口径 = 7 个交易日
    assert cal.trading_days_held("20261105", "20261117", include_current=False) == 7
