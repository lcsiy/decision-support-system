from dss.risk_management import PositionSnapshot, RiskConfig, RiskStateMachine


class FakeCalendar:
    def __init__(self, days):
        self.days = days

    def trading_days_held(self, entry_date, current_date):
        return self.days


def pos(**overrides):
    base = dict(
        ts_code="000430.SZ",
        entry_date="20260907",
        entry_price=8.08,
        current_price=7.28,
        trade_date="20260914",
        stop_price=7.68,
        highest_price=8.08,
    )
    base.update(overrides)
    return PositionSnapshot(**base)


def test_hard_stop_sells_even_if_llm_hold():
    decision = RiskStateMachine().evaluate(pos(current_price=7.60, llm_verdict="HOLD"))
    assert decision.action == "SELL"
    assert decision.reason == "STOP_LOSS"
    assert decision.llm_overrideable is False


def test_limit_down_is_deferred():
    decision = RiskStateMachine().evaluate(pos(current_price=7.20, limit_down_price=7.25))
    assert decision.action == "SELL"
    assert decision.executable is False
    assert decision.deferred is True


def test_time_stop_uses_trading_calendar():
    decision = RiskStateMachine().evaluate(
        pos(current_price=7.90, stop_price=7.00, highest_price=8.08),
        calendar=FakeCalendar(12),
    )
    assert decision.action == "SELL"
    assert decision.reason == "TIME_STOP"
    assert decision.metrics["hold_days_trading"] == 12


def test_time_stop_exempt_with_profit():
    decision = RiskStateMachine().evaluate(
        pos(current_price=9.00, stop_price=8.00, highest_price=9.00),
        calendar=FakeCalendar(12),
    )
    assert decision.action == "HOLD"


def test_trailing_stop_000429():
    # 关闭 PROFIT_TO_LOSS 以单独验证移动止盈规则
    decision = RiskStateMachine(RiskConfig(profit_to_loss_activate_pct=10.0)).evaluate(pos(
        ts_code="000429.SZ",
        entry_price=14.254,
        stop_price=12.0,
        highest_price=15.06,
        current_price=13.23,
    ))
    assert decision.action == "SELL"
    assert decision.reason == "TRAILING_STOP"
    assert decision.metrics["giveback_ratio"] >= 1 / 3


def test_profit_to_loss_000333():
    decision = RiskStateMachine().evaluate(pos(
        ts_code="000333.SZ",
        entry_price=84.575,
        stop_price=80.0,
        highest_price=88.95,
        current_price=83.5,
    ))
    assert decision.action == "SELL"
    assert decision.reason == "PROFIT_TO_LOSS"


def test_hold_when_nothing_triggers():
    decision = RiskStateMachine().evaluate(pos(
        entry_price=10.0, stop_price=9.5, highest_price=10.3, current_price=10.2,
    ))
    assert decision.action == "HOLD"
