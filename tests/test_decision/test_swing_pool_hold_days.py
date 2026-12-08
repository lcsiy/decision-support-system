import json
from types import SimpleNamespace

from dss.decision_core.swing_pool import SwingPool


def make_pool(tmp_path):
    pool_file = tmp_path / "swing_pool.json"
    pool_file.write_text(json.dumps({
        "version": "1.0",
        "pool": [{
            "ts_code": "000001.SZ",
            "name": "平安银行",
            "buy_date": "20260101",
            "buy_price": 10.0,
            "buy_composite_score": 80,
            "stop_loss_price": 9.5,
            "take_profit_price": 11.0,
            "highest_since_buy": 10.2,
            "hold_days": 49,
            "buy_factors": {},
            "daily_log": [{"date": "20260101", "close": 10.0, "pct_chg": 0, "signal": "ENTRY"}],
        }],
        "trade_history": [],
    }), encoding="utf-8")
    return SwingPool(SimpleNamespace(SWING_POOL_FILE=pool_file)), pool_file


def test_execute_sell_uses_hold_days_override(tmp_path):
    pool, pool_file = make_pool(tmp_path)
    pool.execute_sell(
        ts_code="000001.SZ", exit_price=9.8, reason="RULE_TEST",
        trade_date="20260110", hold_days=5,
    )
    data = json.loads(pool_file.read_text(encoding="utf-8"))
    assert data["trade_history"][0]["hold_days"] == 5


def test_log_daily_snapshot_uses_hold_days_override(tmp_path):
    pool, pool_file = make_pool(tmp_path)
    pool.log_daily_snapshot(
        ts_code="000001.SZ", date="20260110", close=10.1,
        pct_chg=1.0, sell_check={"decision": "HOLD"}, hold_days=7,
    )
    data = json.loads(pool_file.read_text(encoding="utf-8"))
    assert data["pool"][0]["hold_days"] == 7
