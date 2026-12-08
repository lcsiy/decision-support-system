import pytest

from dss.data_layer.data_validation import (
    DataValidationError,
    is_tradable,
    require_tradable,
    validate_market_row,
)
from dss.data_layer.trading_calendar import TradeCalendar


def cal():
    return TradeCalendar(days={"20261008": True, "20261009": True})


def valid_row():
    return {
        "trade_date": "2026-10-08",
        "price": 10.0,
        "volume": 10000,
        "amount": 100000.0,
        "pre_close": 9.8,
    }


def codes(issues):
    return {i.code for i in issues}


def test_valid_row_passes():
    assert validate_market_row(valid_row(), "20261008", calendar=cal(), prev_close=9.8) == []


def test_zero_amount_fails():
    row = valid_row()
    row["amount"] = 0
    assert "AMOUNT_ZERO" in codes(validate_market_row(row, "20261008"))


def test_zero_volume_fails():
    row = valid_row()
    row["volume"] = 0
    assert "VOLUME_ZERO" in codes(validate_market_row(row, "20261008"))


def test_missing_price_fails():
    row = valid_row()
    row["price"] = 0
    assert "PRICE_MISSING" in codes(validate_market_row(row, "20261008"))


def test_stale_quote_fails():
    row = valid_row()
    row["trade_date"] = "2026-10-07"
    assert "STALE_QUOTE" in codes(validate_market_row(row, "20261008", calendar=cal()))


def test_price_jump_fails():
    row = valid_row()
    row["price"] = 14.0
    assert "PRICE_JUMP" in codes(validate_market_row(row, "20261008", prev_close=9.8, max_jump=0.2))


def test_suspended_fails():
    row = valid_row()
    row["trade_status"] = "停牌"
    assert "SUSPENDED" in codes(validate_market_row(row, "20261008"))


def test_require_tradable_raises():
    row = valid_row()
    row["amount"] = 0
    ok, issues = is_tradable(row, "20261008")
    assert ok is False and issues
    with pytest.raises(DataValidationError):
        require_tradable(row, "20261008")
