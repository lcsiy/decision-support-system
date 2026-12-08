from dss.risk_management import AccountKillSwitch, AccountState


def test_drawdown_triggers_and_does_not_auto_recover():
    guard = AccountKillSwitch(max_drawdown_pct=0.10)
    bad = guard.evaluate(AccountState(equity=880_000, peak_equity=1_000_000))
    assert bad.triggered is True
    assert bad.action == "STOP_NEW"

    good = guard.evaluate(AccountState(equity=1_000_000, peak_equity=1_000_000))
    assert good.triggered is True  # 不自动恢复

    reset = guard.reset("人工复核通过")
    assert reset.triggered is False
    assert guard.evaluate(AccountState(equity=1_000_000, peak_equity=1_000_000)).triggered is False


def test_consecutive_losses_trigger():
    guard = AccountKillSwitch(max_consecutive_losses=5)
    assert guard.evaluate(AccountState(equity=1_000_000, peak_equity=1_000_000, consecutive_losses=4)).triggered is False
    assert guard.evaluate(AccountState(equity=1_000_000, peak_equity=1_000_000, consecutive_losses=5)).triggered is True


def test_data_failure_triggers():
    guard = AccountKillSwitch()
    decision = guard.evaluate(AccountState(equity=1_000_000, peak_equity=1_000_000, data_ok=False))
    assert decision.triggered is True
    assert "数据" in " ".join(decision.reasons)


def test_reset_requires_reason():
    guard = AccountKillSwitch()
    guard.evaluate(AccountState(equity=900_000, peak_equity=1_000_000))
    try:
        guard.reset("")
    except ValueError:
        pass
    else:
        raise AssertionError("reset 空原因应报错")
