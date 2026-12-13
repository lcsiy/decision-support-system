from dss.backtest.gates import (
    LiveGateConfig,
    check_advisory_gate,
    check_promotion_gate,
)


def test_promotion_gate_requires_all_evidence():
    ok, reasons = check_promotion_gate(
        backtest_ok=False, shadow_passed=False, shadow_days=79, paper_weeks=0,
    )
    assert ok is False
    assert "回测未过门槛" in reasons
    assert "shadow 一致率未过门槛" in reasons
    assert any("paper" in r for r in reasons)


def test_promotion_gate_passes_only_with_full_evidence():
    ok, reasons = check_promotion_gate(
        backtest_ok=True, shadow_passed=True, shadow_days=25, paper_weeks=8,
    )
    assert ok is True
    assert reasons == ()


def test_live_gate_default_removes_hard_time_lock_and_advisory_gate():
    assert LiveGateConfig().min_paper_weeks == 0

    ok, reasons = check_promotion_gate(
        backtest_ok=True,
        shadow_passed=True,
        shadow_days=0,
        paper_weeks=0,
        min_shadow_days=0,
        min_paper_weeks=0,
    )
    assert ok is True
    assert reasons == ()

    ok_adv, reasons_adv = check_advisory_gate(kill_switch_active=False, data_ok=True)
    assert ok_adv is True
    assert reasons_adv == ()

    blocked, block_reasons = check_advisory_gate(kill_switch_active=True, data_ok=False)
    assert blocked is False
    assert len(block_reasons) == 2


def test_evidence_requires_actual_tests_and_activity():
    from dss.backtest.gates import assess_evidence
    from dss.backtest.validation import probability_of_backtest_overfitting
    old = dict(count=130, avg_pnl_pct=1.199, max_drawdown_pct=-5.49, t_stat=3.2)
    assert assess_evidence(old)["status"] == "证据不足"
    assert probability_of_backtest_overfitting([[1, 2, 3, 4]]) is None
    old.update(net_pnl=32314.84, days=1115, held_days=213, longest_flat=901,
               dsr=.98, pbo=.2, cost_stress_positive=True, out_of_sample_positive=True)
    rejected = assess_evidence(old)
    assert rejected["status"] == "未通过" and "901" in str(rejected)
    old.update(held_days=1070, longest_flat=5)
    assert assess_evidence(old)["status"] == "通过"
    for key in old:
        for bad in [None, float("nan"), float("inf"), "invalid"]:
            assert assess_evidence({**old, key: bad})["status"] != "通过", key


def test_yearly_report_consumes_observed_account_and_registered_forward_only(tmp_path, monkeypatch):
    import sys
    import json
    from scripts import walk_forward_report as report

    monkeypatch.setattr(report, "_PROJECT_ROOT", tmp_path)
    reports = tmp_path/"data/reports"
    reports.mkdir(parents=True)
    run_id = "a"*64
    values = [2., -1.]*70
    for name, score in [("a", .5), ("b", -.5)]:
        for year in range(2022, 2026):
            metrics = dict(run_id=run_id, avg_pnl_pct=score, days=240, held_days=220, longest_flat=4,
                           net_pnl=12000, max_drawdown_pct=-7, double_cost_net=8300, market_complete=True)
            data = dict(metrics=metrics, trade_pnls=values, cost_stress_positive=True)
            (reports/f"backtest_{name}_{year}0101_{year}1231.json").write_text(json.dumps(data))
    monkeypatch.setattr(sys, "argv", ["walk", "--strategy", "a", "--family", "a", "b"])
    assert report.main() == 1
    assert "独立样本外" in (reports/"walk_forward_a.json").read_text()
    path = tmp_path/"data/validation/forward"/run_id
    path.mkdir(parents=True)
    record = dict(start="20260104", run_id=run_id, registered_before_start=True, status="已收集",
                  days=60, mixed=False, out_of_sample_positive=True)
    (path/"20260104.json").write_text(json.dumps(record))
    assert report.main() == 0
    assert json.loads((reports/"walk_forward_a.json").read_text())["test"]["metrics"]["held_days"] == 220
    monkeypatch.setattr(sys, "argv", ["walk", "--strategy", "a"])
    assert report.main() == 1
    assert json.loads((reports/"walk_forward_a.json").read_text())["pbo_strategy_selection"] is None
