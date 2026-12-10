import sqlite3

import pytest

from dss.ledger.db import init_db
from dss.ledger.execution import (
    can_sell_position,
    create_order,
    open_position,
    order_with_fills,
    record_fill,
)
from dss.ledger.fees import FeeModel


def test_partial_then_filled():
    conn = init_db(":memory:")
    order_id = create_order(conn, "000001.SZ", "buy", 10.0, 1000)
    first = record_fill(conn, order_id, 10.1, 400)
    assert first["status"] == "partial"
    second = record_fill(conn, order_id, 10.2, 600)
    assert second["status"] == "filled"
    state = order_with_fills(conn, order_id)
    assert len(state["fills"]) == 2
    assert state["order"]["status"] == "filled"
    assert state["order"]["cum_qty"] == 1000
    assert state["order"]["leaves_qty"] == 0
    assert state["order"]["avg_px"] == pytest.approx((10.1 * 400 + 10.2 * 600) / 1000)
    conn.close()


def test_client_order_id_is_idempotent():
    conn = init_db(":memory:")
    first = create_order(
        conn, "000001.SZ", "buy", 10.0, 1000,
        client_order_id="client-1", strategy_id="momentum-daily-v1", sleeve_id="momentum",
    )
    second = create_order(
        conn, "000001.SZ", "buy", 10.0, 1000,
        client_order_id="client-1", strategy_id="momentum-daily-v1", sleeve_id="momentum",
    )
    assert first == second == "client-1"
    assert conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 1
    row = conn.execute("SELECT * FROM orders WHERE order_id='client-1'").fetchone()
    assert row["strategy_id"] == "momentum-daily-v1"
    assert row["sleeve_id"] == "momentum"
    conn.close()


def test_t_plus_one():
    conn = init_db(":memory:")
    pid = open_position(conn, "000001.SZ", "20260105", 10.0, 1000)
    ok, reason = can_sell_position(conn, pid, "20260105")
    assert ok is False and "T+1" in reason
    ok, reason = can_sell_position(conn, pid, "20260106")
    assert ok is True
    conn.close()


def test_t_plus_one_is_per_position_and_sleeve():
    conn = init_db(":memory:")
    p1 = open_position(
        conn, "000001.SZ", "20260105", 10.0, 100,
        strategy_id="momentum-daily-v1", sleeve_id="momentum",
    )
    p2 = open_position(
        conn, "000001.SZ", "20260104", 10.0, 100,
        strategy_id="oversold-reversal-v1", sleeve_id="oversold",
    )
    assert can_sell_position(conn, p1, "20260105")[0] is False
    assert can_sell_position(conn, p2, "20260105")[0] is True
    conn.close()


def test_duplicate_open_position_rejected():
    conn = init_db(":memory:")
    open_position(conn, "000001.SZ", "20260105", 10.0, 1000)
    with pytest.raises(sqlite3.IntegrityError):
        open_position(conn, "000001.SZ", "20260106", 10.1, 1000)
    conn.close()


def test_fee_model_net_pnl():
    model = FeeModel()
    buy = model.calculate(10.0, 1000, "buy")
    sell = model.calculate(11.0, 1000, "sell")
    assert buy["total_fees"] == pytest.approx(10.10)
    assert sell["total_fees"] == pytest.approx(16.11)

    result = model.net_pnl(10.0, 11.0, 1000)
    assert result["gross_pnl"] == pytest.approx(1000.0)
    assert result["net_pnl"] == pytest.approx(973.79)
    assert result["net_pct"] < 10.0
