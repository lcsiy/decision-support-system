import json

from dss.governance.llm_ab import compare_llm_value
from dss.governance.monitoring import Alert, build_ops_report, check_alerts, write_alerts


def test_llm_ab_value_gate():
    baseline = {"avg_pnl_pct": 0.1, "win_rate": 45, "max_drawdown_pct": -10, "count": 100}
    better = {"avg_pnl_pct": 0.4, "win_rate": 48, "max_drawdown_pct": -9, "count": 100}
    worse = {"avg_pnl_pct": 0.0, "win_rate": 40, "max_drawdown_pct": -12, "count": 100}
    assert compare_llm_value(baseline, better)["has_incremental_value"] is True
    assert compare_llm_value(baseline, worse)["has_incremental_value"] is False


def test_monitoring_alerts_and_report(tmp_path):
    alerts = check_alerts(
        data_ok=False,
        stale_data=True,
        risk_triggers=["STOP_LOSS 000001.SZ"],
        execution_failures=["跌停未成交"],
        deviation={"within_tolerance": False, "breaches": ["avg_pnl_pct"], "deltas": {"avg_pnl_pct": -2}},
    )
    codes = {a.code for a in alerts}
    assert {"DATA_FAILURE", "STALE_DATA", "RISK_TRIGGER", "EXECUTION_FAILURE", "PAPER_DEVIATION"} <= codes

    path = tmp_path / "alerts.jsonl"
    assert write_alerts(alerts, path) == len(alerts)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert json.loads(lines[0])["severity"] == "critical"

    report = build_ops_report(
        "20260105", alerts,
        metrics={"count": 10, "win_rate": 40, "avg_pnl_pct": -0.5, "equal_weight_simple_pct": -1.5, "max_drawdown_pct": -8},
        positions={"000001.SZ": {"qty": 100}},
    )
    assert "DSS 运维日报" in report
    assert "DATA_FAILURE" in report
    assert "000001.SZ" in report


def test_monitoring_data_blocked_and_report_section():
    alerts = check_alerts(
        blocked_by_data=True,
        data_reasons=["realtime_breadth: 缺失"],
    )
    assert any(a.code == "DATA_BLOCKED" for a in alerts)

    report = build_ops_report(
        "20260105", alerts,
        data_audit={
            "blocked_by_data": True,
            "reasons": ["realtime_breadth: 缺失"],
            "gaps": ["disclosure_date: future calendar empty"],
            "sources": [{
                "dataset": "realtime_price", "source": "realtime",
                "as_of": "20260105", "is_stale": False,
                "coverage": 5224, "data_gap": None,
            }],
        },
    )
    assert "## 数据状态" in report
    assert "BLOCKED" in report
    assert "realtime_breadth: 缺失" in report
    assert "disclosure_date" in report
    assert "coverage=5224" in report
    assert "为什么今天没有交易" not in report


def test_strategy_and_concentration_alerts():
    alerts = check_alerts(
        strategy_failures=["momentum-daily-v1: boom"],
        concentration_breaches=["银行 3 只"],
    )
    codes = {a.code for a in alerts}
    assert {"STRATEGY_FAILURE", "CONCENTRATION_BREACH"} <= codes


def test_report_includes_strategy_metrics():
    report = build_ops_report(
        "20260105", [],
        strategy_metrics={
            "momentum-daily-v1": {"count": 12, "win_rate": 41.67, "avg_pnl_pct": -0.3, "max_drawdown_pct": -5.2},
            "oversold-reversal-v1": {"count": 3, "win_rate": 66.67, "avg_pnl_pct": 0.5, "max_drawdown_pct": -1.1},
        },
    )
    assert "## 分策略" in report
    assert "momentum-daily-v1" in report
    assert "oversold-reversal-v1" in report
    assert "-0.30%" in report or "-0.3%" in report
