import json
from pathlib import Path

import pytest

from dss.ledger.db import init_db
from dss.performance.metrics import PerformanceEngine, compute_trade_metrics


def test_compute_trade_metrics_basic():
    m = compute_trade_metrics([10.0, -5.0, -2.0], weight=1 / 3)
    assert m["count"] == 3
    assert m["wins"] == 1
    assert m["win_rate"] == pytest.approx(33.33, abs=0.01)
    assert m["sum_pnl_pct"] == pytest.approx(3.0)
    assert m["equal_weight_simple_pct"] == pytest.approx(1.0)
    assert m["small_sample"] is True
    assert m["t_stat"] != 0


def test_full_compound_and_equal_compound_differ():
    m = compute_trade_metrics([10.0, -10.0], weight=1 / 3)
    assert m["full_compound_pct"] == pytest.approx(-1.0, abs=0.01)
    assert m["equal_weight_compound_pct"] == pytest.approx(-0.11, abs=0.05)


def test_ledger_report(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    conn.execute(
        "INSERT INTO positions(position_id, ts_code, status, entry_date, exit_date, entry_price, exit_price, created_at, updated_at) "
        "VALUES ('p1', '000001.SZ', 'closed', '20260101', '20260110', 10, 11, 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO positions(position_id, ts_code, status, entry_date, exit_date, entry_price, exit_price, created_at, updated_at) "
        "VALUES ('p2', '000002.SZ', 'closed', '20260102', '20260111', 10, 9.5, 'x', 'x')"
    )
    conn.commit()
    report = PerformanceEngine().from_ledger(conn, weight=1 / 3, benchmark_pct=1.0)
    assert report.metrics["count"] == 2
    assert report.metrics["sum_pnl_pct"] == pytest.approx(5.0)
    assert report.benchmark_pct == 1.0
    conn.close()


def test_per_strategy_and_combined_report(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    rows = [
        ("p1", "000001.SZ", "momentum-daily-v1", "momentum", 10, 11),
        ("p2", "000002.SZ", "trend-pullback-v1", "trend", 10, 9.5),
        ("p3", "000003.SZ", "momentum-daily-v1", "momentum", 10, 10.2),
    ]
    for pid, code, sid, sleeve, entry, exit_ in rows:
        conn.execute(
            "INSERT INTO positions(position_id, ts_code, strategy_id, sleeve_id, status, "
            "entry_date, exit_date, entry_price, exit_price, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'closed', '20260101', '20260110', ?, ?, 'x', 'x')",
            (pid, code, sid, sleeve, entry, exit_),
        )
    conn.commit()
    report = PerformanceEngine().from_ledger_by_strategy(conn, weight=1 / 3)
    assert set(report.by_strategy) == {"momentum-daily-v1", "trend-pullback-v1"}
    assert report.by_strategy["momentum-daily-v1"].metrics["count"] == 2
    assert report.combined.metrics["count"] == 3
    assert report.combined.metrics["sum_pnl_pct"] == pytest.approx(10 + (-5) + 2)
    conn.close()


def test_real_baseline_26_trades_if_available():
    pool_path = Path(__file__).resolve().parents[2] / "data" / "swing" / "swing_pool.json"
    if not pool_path.exists():
        pytest.skip("真实交易数据不存在")
    from scripts.baseline_performance import dedup_trades

    history = json.loads(pool_path.read_text(encoding="utf-8")).get("trade_history", [])
    dedup, _ = dedup_trades(history)
    m = compute_trade_metrics([t["pnl_pct"] for t in dedup], weight=1 / 3)
    assert m["count"] == 26
    assert m["sum_pnl_pct"] == pytest.approx(-51.67, abs=0.1)
    assert m["equal_weight_simple_pct"] == pytest.approx(-17.22, abs=0.1)
