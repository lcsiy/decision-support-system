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
