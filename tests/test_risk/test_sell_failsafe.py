from dss.risk_management import finalize_sell_decision
from dss.risk_management.types import OrderIntent


def sell_intent(reason="STOP_LOSS"):
    return OrderIntent(action="SELL", reason=reason, llm_overrideable=False)


def hold_intent():
    return OrderIntent(action="HOLD", reason="HOLD", llm_overrideable=True)


def test_quant_sell_wins_over_llm_hold():
    decision = finalize_sell_decision(sell_intent(), llm_verdict="HOLD")
    assert decision.action == "SELL"
    assert decision.source == "rule"


def test_quant_sell_wins_over_llm_error():
    decision = finalize_sell_decision(sell_intent(), llm_error="timeout")
    assert decision.action == "SELL"
    assert decision.source == "rule"
    assert decision.degraded is False


def test_llm_error_with_quant_hold_is_degraded_hold():
    decision = finalize_sell_decision(hold_intent(), llm_error="timeout")
    assert decision.action == "HOLD"
    assert decision.source == "degraded"
    assert decision.degraded is True


def test_llm_can_sell_when_quant_holds():
    decision = finalize_sell_decision(hold_intent(), llm_verdict="SELL")
    assert decision.action == "SELL"
    assert decision.source == "llm"
    assert decision.llm_overrideable is True
