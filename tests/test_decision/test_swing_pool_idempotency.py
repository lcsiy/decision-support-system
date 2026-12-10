import json
from types import SimpleNamespace

import pytest

from dss.decision_core.swing_pool import SwingPool


def entry(ts_code="000001.SZ", buy_date="20260105", buy_price=10.0):
    return {
        "ts_code": ts_code,
        "name": ts_code,
        "buy_date": buy_date,
        "buy_price": buy_price,
        "buy_composite_score": 80,
        "stop_loss_price": buy_price * 0.95,
        "take_profit_price": buy_price * 1.10,
        "highest_since_buy": buy_price,
        "hold_days": 0,
        "buy_factors": {},
        "daily_log": [{"date": buy_date, "close": buy_price, "pct_chg": 0, "signal": "ENTRY"}],
    }


def make_pool(tmp_path, entries):
    path = tmp_path / "swing_pool.json"
    path.write_text(json.dumps({
        "version": "1.0", "pool": entries, "trade_history": [],
    }), encoding="utf-8")
    return SwingPool(SimpleNamespace(SWING_POOL_FILE=path)), path


def test_duplicate_add_rejected(tmp_path):
    pool, path = make_pool(tmp_path, [])
    pool.add_to_pool("000001.SZ", "平安银行", "20260105", 10.0)
    pool.add_to_pool("000001.SZ", "平安银行", "20260106", 10.1)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["pool"]) == 1
    assert data["pool"][0]["buy_date"] == "20260105"


def test_strategy_and_sleeve_propagate_to_pool_and_history(tmp_path):
    pool, path = make_pool(tmp_path, [])
    pool.add_to_pool(
        "000001.SZ", "平安银行", "20260105", 10.0,
        strategy_id="momentum-daily-v1", sleeve_id="momentum",
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pool"][0]["strategy_id"] == "momentum-daily-v1"
    assert data["pool"][0]["sleeve_id"] == "momentum"

    pool.execute_sell("000001.SZ", 11.0, "TEST", "20260110")
    history = json.loads(path.read_text(encoding="utf-8"))["trade_history"]
    assert history[0]["strategy_id"] == "momentum-daily-v1"
    assert history[0]["sleeve_id"] == "momentum"


def test_sell_records_each_legacy_duplicate(tmp_path):
    pool, path = make_pool(tmp_path, [
        entry("000001.SZ", "20260105", 10.0),
        entry("000001.SZ", "20260106", 10.5),
    ])
    pool.execute_sell("000001.SZ", 11.0, "TEST", "20260110", hold_days=3)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pool"] == []
    assert len(data["trade_history"]) == 2
    assert {round(t["pnl_pct"], 2) for t in data["trade_history"]} == {10.0, 4.76}
    assert all(t["hold_days"] == 3 for t in data["trade_history"])


@pytest.mark.parametrize("code,buy_prices,sell_price,expected", [
    ("605338.SH", [20.35, 20.79], 21.83, {7.27, 5.0}),
    ("000524.SZ", [9.75, 10.08], 10.51, {7.79, 4.27}),
    ("000048.SZ", [23.70, 23.70], 22.37, {-5.61}),
])
def test_historical_duplicate_codes(tmp_path, code, buy_prices, sell_price, expected):
    pool, path = make_pool(tmp_path, [
        entry(code, "20260105", buy_prices[0]),
        entry(code, "20260106", buy_prices[1]),
    ])
    pool.execute_sell(code, sell_price, "TEST", "20260110")
    data = json.loads(path.read_text(encoding="utf-8"))
    pnls = {round(t["pnl_pct"], 2) for t in data["trade_history"]}
    assert pnls == expected
    assert len(data["trade_history"]) == 2
