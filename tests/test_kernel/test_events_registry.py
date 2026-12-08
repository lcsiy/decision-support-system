from typing import Any, Dict, List

import pytest

from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
)
from dss.kernel.events import Event, EventBus
from dss.kernel.kernel import TradingKernel
from dss.kernel.registry import StrategyRegistry


class FakeClock:
    def now_iso(self):
        return "2026-01-05T14:30:00"

    def today(self):
        return "20260105"


class FakeCalendar:
    def is_open(self, trade_date):
        return True

    def prev_open(self, trade_date):
        return trade_date

    def next_open(self, trade_date):
        return trade_date


class FakeBroker:
    def submit(self, intent):
        return "order-1"

    def cancel(self, order_id):
        return True

    def positions(self):
        return []


class FakeLedger:
    def record_fill(self, trade):
        return None

    def positions(self):
        return []

    def equity(self):
        return 1_000_000.0


class FakeMarketData:
    def snapshot(self, trade_date, as_of, codes=None):
        bar = Bar(trade_date=trade_date, open=10, high=11, low=9, close=10.5, is_synthetic=True)
        return MarketSnapshot(
            as_of=as_of, trade_date=trade_date, source="daily",
            adjustment="none", is_intraday=False, bars=(bar,),
        )

    def realtime_quotes(self, codes):
        return {}

    def realtime_breadth(self, trade_date, codes=None, min_coverage=1000):
        raise RuntimeError("not used")

    def daily_history(self, ts_code, start_date, end_date):
        return []


def meta(sid="fake-strategy"):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
    )


class FakeStrategy:
    def __init__(self, sid="fake-strategy", fail=False):
        self.metadata = meta(sid)
        self.fail = fail

    def build_universe(self, snapshot, portfolio):
        return ["000001.SZ"]

    def generate_signals(self, snapshot, portfolio):
        if self.fail:
            raise RuntimeError("boom")
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of, confidence=0.6,
        )]

    def review_position(self, position, snapshot):
        return {}

    def plan_exit(self, position, snapshot):
        return None


def test_event_bus_publish_and_clear():
    bus = EventBus()
    seen = []
    bus.subscribe("X", lambda e: seen.append(e.payload["v"]))
    bus.publish(Event("X", {"v": 1}))
    assert seen == [1]
    bus.clear()
    bus.publish(Event("X", {"v": 2}))
    assert seen == [1]


def test_registry_register_enable_disable():
    registry = StrategyRegistry()
    s1 = FakeStrategy("s1")
    s2 = FakeStrategy("s2")
    registry.register(s1)
    registry.register(s2)
    assert len(registry.enabled()) == 2
    registry.disable("s1")
    assert [s.metadata.strategy_id for s in registry.enabled()] == ["s2"]
    registry.enable("s1")
    assert len(registry.enabled()) == 2
    with pytest.raises(ValueError):
        registry.register(FakeStrategy("s1"))


def test_registry_rejects_missing_metadata_and_bad_version():
    class NoMeta:
        pass

    class BadVersion:
        metadata = StrategyMetadata(
            strategy_id="bad-version", name="bad", horizon=Horizon.SHORT_1_2D,
            capital_weight=0.1, max_hold_days=1, risk_profile={"risk_per_trade_pct": 0.01},
            version="1.0.0",
        )

    registry = StrategyRegistry()
    with pytest.raises(ValueError):
        registry.register(NoMeta())
    registry.register(BadVersion())
    with pytest.raises(ValueError):
        registry.register(BadVersion())


def test_kernel_run_once_and_strategy_failure_isolation():
    bus = EventBus()
    failed = []
    bus.subscribe("StrategyFailed", lambda e: failed.append(e.payload["strategy_id"]))
    registry = StrategyRegistry()
    registry.register(FakeStrategy("good"))
    registry.register(FakeStrategy("bad", fail=True))
    kernel = TradingKernel(
        market_data=FakeMarketData(),
        broker=FakeBroker(),
        ledger=FakeLedger(),
        clock=FakeClock(),
        calendar=FakeCalendar(),
        registry=registry,
        event_bus=bus,
    )
    result = kernel.run_once()
    assert result["trade_date"] == "20260105"
    assert len(result["signals"]) == 1
    assert result["signals"][0].strategy_id == "good"
    assert failed == ["bad"]
