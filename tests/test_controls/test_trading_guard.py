import json

import pytest

from dss.controls.trading_guard import TradingGuard


def make_guard(tmp_path, mode="off"):
    return TradingGuard(
        mode=mode,
        kill_switch_path=tmp_path / "kill_switch.json",
        audit_path=tmp_path / "audit.jsonl",
    )


def test_default_off_blocks_new_positions(tmp_path):
    guard = make_guard(tmp_path, mode="off")
    assert guard.allow_new_positions() is False
    assert guard.allow_orders() is False
    assert guard.kill_switch_active() is False


def test_paper_allows_orders_when_no_kill_switch(tmp_path):
    guard = make_guard(tmp_path, mode="paper")
    assert guard.allow_new_positions() is True
    assert guard.allow_orders() is True


def test_kill_switch_blocks_and_audits(tmp_path):
    guard = make_guard(tmp_path, mode="live")
    guard.activate_kill_switch("手动熔断", actor="test")
    assert guard.kill_switch_active() is True
    assert guard.allow_new_positions() is False
    assert guard.allow_orders() is False
    assert guard.allow_manual_risk_reduction() is False

    audit_lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(audit_lines) == 1
    record = json.loads(audit_lines[0])
    assert record["event"] == "kill_switch_on"
    assert record["reason"] == "手动熔断"


def test_kill_switch_off_restores(tmp_path):
    guard = make_guard(tmp_path, mode="paper")
    guard.activate_kill_switch("test", actor="test")
    guard.deactivate_kill_switch("恢复", actor="test")
    assert guard.kill_switch_active() is False
    assert guard.allow_orders() is True


def test_corrupt_kill_switch_fails_closed(tmp_path):
    path = tmp_path / "kill_switch.json"
    path.write_text("{not-json", encoding="utf-8")
    guard = TradingGuard(mode="live", kill_switch_path=path, audit_path=tmp_path / "audit.jsonl")
    assert guard.kill_switch_active() is True
    assert guard.allow_orders() is False


def test_invalid_mode_rejected(tmp_path):
    with pytest.raises(ValueError):
        TradingGuard(mode="turbo", kill_switch_path=tmp_path / "k.json", audit_path=tmp_path / "a.jsonl")
