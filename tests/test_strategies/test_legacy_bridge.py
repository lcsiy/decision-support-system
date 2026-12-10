from types import SimpleNamespace

from dss.adapters.legacy_swing import LegacySwingAdapter
from dss.domain.models import MarketSnapshot, SignalAction
from dss.strategies.momentum_swing import MomentumSwingStrategy


def legacy_result():
    return {
        "date": "20260105",
        "new_picks": [{
            "ts_code": "000001.SZ", "name": "平安银行",
            "entry_price": 10.0, "stop_loss": 9.5, "take_profit": 10.5,
            "buy_composite_score": 80.0, "position_pct": 5.0, "rank": 1,
        }],
        "pool_review": {
            "sell_decisions": [{
                "ts_code": "000002.SZ", "exit_price": 9.8,
                "reason": "RULE_STOP_LOSS", "confidence": 90, "pnl_pct": -2.0,
            }],
            "hold_checks": [{"ts_code": "000003.SZ", "reason": "HOLD"}],
        },
    }


def test_legacy_adapter_converts_signals_and_reviews():
    adapter = LegacySwingAdapter()
    signals = adapter.to_signals(legacy_result())
    assert len(signals) == 1
    assert signals[0].strategy_id == "momentum-swing-legacy"
    assert signals[0].sleeve_id == "swing-legacy"
    assert signals[0].stop_price == 9.5
    assert signals[0].confidence == 0.8

    reviews = adapter.to_reviews(legacy_result())
    assert {r.ts_code: r.action for r in reviews} == {
        "000002.SZ": SignalAction.SELL,
        "000003.SZ": SignalAction.HOLD,
    }
    assert reviews[0].urgency == "high"


def test_legacy_adapter_does_not_change_orchestrator_run():
    class FakeOrchestrator:
        def __init__(self):
            self.calls = []

        def run_daily(self, trade_date=None, dry_run=False):
            self.calls.append((trade_date, dry_run))
            return legacy_result()

    orch = FakeOrchestrator()
    result = LegacySwingAdapter().run_orchestrator(orch, trade_date="20260105", dry_run=True)
    assert result["date"] == "20260105"
    assert orch.calls == [("20260105", True)]


def test_momentum_swing_strategy_wraps_legacy_result():
    strategy = MomentumSwingStrategy(legacy_result())
    snap = MarketSnapshot(
        as_of="2026-01-05T14:30:00", trade_date="20260105",
        source="fake", adjustment="none", is_intraday=True,
    )
    assert strategy.build_universe(snap, {}) == ["000001.SZ"]
    assert strategy.generate_signals(snap, {})[0].action is SignalAction.BUY

    position = SimpleNamespace(ts_code="000002.SZ")
    review = strategy.review_position(position, snap)
    assert review.action is SignalAction.SELL
    assert review.reason == "RULE_STOP_LOSS"

    hold = strategy.review_position(SimpleNamespace(ts_code="000003.SZ"), snap)
    assert hold.action is SignalAction.HOLD
