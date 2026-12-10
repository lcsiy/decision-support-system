import pytest

from dss.governance.audit import AuditLog, DecisionRecord
from dss.governance.overrides import OverrideRejected, validate_human_override


def test_audit_record_and_replay(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    decision_id = log.record(DecisionRecord(
        trade_date="20260105", ts_code="000001.SZ", action="SELL",
        rule_version="v12", inputs={"price": 9.0, "stop": 9.5},
        outputs={"reason": "STOP_LOSS"},
    ))
    row = log.get(decision_id)
    assert row["action"] == "SELL"

    replay = log.replay(decision_id, lambda x: "SELL" if x["price"] <= x["stop"] else "HOLD")
    assert replay["match"] is True
    assert replay["actual"] == "SELL"


def test_audit_replay_mismatch(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    decision_id = log.record(DecisionRecord(
        trade_date="20260105", action="SELL", inputs={"price": 10.0, "stop": 9.5},
    ))
    replay = log.replay(decision_id, lambda x: "SELL" if x["price"] <= x["stop"] else "HOLD")
    assert replay["match"] is False


def test_human_actions_logged(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record_human_action("user", "manual_sell", "000001.SZ", "止损", allowed=True)
    rows = log.read_all()
    assert rows[0]["event"] == "human_action"
    assert rows[0]["allowed"] is True


def test_hard_stop_override_rejected():
    with pytest.raises(OverrideRejected):
        validate_human_override("cancel_stop", "000001.SZ", {"cancel_stop": True})
    with pytest.raises(OverrideRejected):
        validate_human_override("raise_position_cap", "000001.SZ", {"raise_position_cap": True})
    with pytest.raises(OverrideRejected):
        validate_human_override("override", "000001.SZ", {"stop_reason": "STOP_LOSS"})
    assert validate_human_override("adjust_take_profit", "000001.SZ", {})["allowed"] is True
