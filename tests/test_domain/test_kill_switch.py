import pytest

from dss.domain.kill_switch import KillMode, KillScope, KillSwitchRegistry
from dss.domain.models import OrderIntent


def intent(side="buy", sleeve="momentum", code="000001.SZ"):
    return OrderIntent(
        intent_id=f"i-{side}", strategy_id="momentum-daily-v1", sleeve_id=sleeve,
        ts_code=code, side=side, qty=100, price=10.0, as_of="20260105",
    )


def test_account_halt_blocks_all_and_manual_reset():
    ks = KillSwitchRegistry()
    ks.trigger(KillScope.ACCOUNT, "account", KillMode.HALT, "回撤超限")
    assert ks.allows(intent("buy")) == (False, "ACCOUNT_HALT")
    assert ks.allows(intent("sell")) == (False, "ACCOUNT_HALT")
    with pytest.raises(ValueError):
        ks.reset(KillScope.ACCOUNT, "account", "自动恢复", actor="system")
    ks.reset(KillScope.ACCOUNT, "account", "人工确认", actor="human")
    assert ks.allows(intent("buy"))[0] is True


def test_sleeve_reduce_only_and_instrument_block():
    ks = KillSwitchRegistry()
    ks.trigger(KillScope.SLEEVE, "momentum", KillMode.REDUCE_ONLY, "sleeve 回撤")
    assert ks.allows(intent("buy", sleeve="momentum"))[0] is False
    assert ks.allows(intent("sell", sleeve="momentum"))[0] is True
    assert ks.allows(intent("buy", sleeve="oversold"))[0] is True

    ks.trigger(KillScope.INSTRUMENT, "000001.SZ", KillMode.HALT, "黑天鹅")
    assert ks.allows(intent("buy", code="000001.SZ"))[0] is False
    assert ks.allows(intent("sell", code="000001.SZ"))[0] is True


def test_reason_required():
    ks = KillSwitchRegistry()
    with pytest.raises(ValueError):
        ks.trigger(KillScope.SLEEVE, "momentum", KillMode.HALT, " ")
    with pytest.raises(ValueError):
        ks.reset(KillScope.SLEEVE, "momentum", "")
