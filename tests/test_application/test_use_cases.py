from dataclasses import replace

import pytest

from dss.application.data_audit import build_data_audit
from dss.application.use_cases import (
    AllocateCapital,
    ExecuteOrders,
    GenerateSignals,
    ReviewPositions,
    RunBacktest,
    RunDailyCycle,
)
from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)
from dss.kernel.registry import StrategyRegistry


class Clock:
    def now_iso(self):
        return "2026-01-05T14:30:00"

    def today(self):
        return "20260105"


class Ledger:
    def __init__(self, equity=1_000_000.0, positions=None):
        self._equity = equity
        self._positions = positions or []

    def record_fill(self, trade):
        pass

    def positions(self):
        return list(self._positions)

    def equity(self):
        return self._equity

    def cash(self):
        return self._equity


class MarketData:
    def snapshot(self, trade_date, as_of, codes=None):
        bar = Bar(trade_date=trade_date, open=10, high=10.5, low=9.9, close=10.2)
        return MarketSnapshot(
            as_of=as_of, trade_date=trade_date, source="fake",
            adjustment="none", is_intraday=False, bars=(bar,),
        )

    def realtime_quotes(self, codes):
        return {}

    def realtime_breadth(self, trade_date, codes=None, min_coverage=1000):
        raise RuntimeError("not used")

    def daily_history(self, ts_code, start_date, end_date):
        return []


class Broker:
    def __init__(self, fail_code=None):
        self.intents = []
        self.fail_code = fail_code

    def submit(self, intent):
        if intent.ts_code == self.fail_code:
            raise RuntimeError("broker down")
        self.intents.append(intent)
        return f"ord-{intent.intent_id}"

    def cancel(self, order_id):
        return True

    def positions(self):
        return []


def metadata(sid="good", risk=0.005, max_hold=2):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=max_hold,
        risk_profile={"risk_per_trade_pct": risk, "max_position_pct": 0.2},
    )


class GoodStrategy:
    def __init__(self, sid="good", stop=9.5, confidence=0.8):
        self.metadata = metadata(sid)
        self.stop = stop
        self.confidence = confidence

    def build_universe(self, snapshot, portfolio):
        return ["000001.SZ"]

    def generate_signals(self, snapshot, portfolio):
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of,
            confidence=self.confidence, entry_price=10.0,
            stop_price=self.stop, sleeve_id="momentum",
        )]

    def review_position(self, position, snapshot):
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.HOLD,
        )

    def plan_exit(self, position, snapshot):
        return None


class FailingStrategy(GoodStrategy):
    def __init__(self):
        super().__init__("bad")

    def generate_signals(self, snapshot, portfolio):
        raise RuntimeError("boom")


def registry_with(*strategies):
    registry = StrategyRegistry()
    for strategy in strategies:
        registry.register(strategy)
    return registry


def snapshot():
    return MarketData().snapshot("20260105", "2026-01-05T14:30:00")


def portfolio(positions=None):
    return {
        "equity": 1_000_000.0,
        "cash": 1_000_000.0,
        "positions": positions or [],
        "prices": {"000001.SZ": 10.0},
        "sectors": {"000001.SZ": "银行"},
    }


def test_generate_signals_isolates_strategy_failure():
    batch = GenerateSignals(registry_with(GoodStrategy(), FailingStrategy())).run(snapshot(), portfolio())
    assert len(batch.signals) == 1
    assert batch.failures[0]["strategy_id"] == "bad"


def test_allocate_capital_lot_rounding_and_missing_stop():
    batch = GenerateSignals(registry_with(GoodStrategy())).run(snapshot(), portfolio())
    result = AllocateCapital(registry_with(GoodStrategy())).run(batch, portfolio())
    assert len(result.intents) == 1
    assert result.intents[0].qty % 100 == 0
    assert result.intents[0].sleeve_id == "momentum"

    bad_batch = GenerateSignals(registry_with(GoodStrategy(stop=None))).run(snapshot(), portfolio())
    bad = AllocateCapital(registry_with(GoodStrategy(stop=None))).run(bad_batch, portfolio())
    assert bad.intents == []
    assert bad.rejections[0].reason == "missing_stop_price"


def test_allocate_capital_blocked_by_data_and_duplicate():
    batch = GenerateSignals(registry_with(GoodStrategy())).run(snapshot(), portfolio())
    blocked = AllocateCapital(registry_with(GoodStrategy())).run(
        batch, portfolio(), allow_new_risk=False,
    )
    assert blocked.intents == []
    assert blocked.rejections[0].reason == "blocked_by_data"

    held = Position(
        position_id="p1", strategy_id="good", sleeve_id="momentum",
        ts_code="000001.SZ", qty=100, entry_price=10.0, entry_date="20260102",
    )
    dup = AllocateCapital(registry_with(GoodStrategy())).run(
        batch, portfolio(positions=[held]), allow_new_risk=True,
    )
    assert dup.intents == []
    assert dup.rejections[0].reason == "already_held"


def test_execute_orders_isolates_broker_failure():
    broker = Broker(fail_code="000002.SZ")
    from dss.domain.models import OrderIntent
    intents = [
        OrderIntent(intent_id="i1", strategy_id="good", sleeve_id="momentum",
                    ts_code="000001.SZ", side="buy", qty=100, price=10.0, as_of="20260105"),
        OrderIntent(intent_id="i2", strategy_id="good", sleeve_id="momentum",
                    ts_code="000002.SZ", side="buy", qty=100, price=10.0, as_of="20260105"),
    ]
    result = ExecuteOrders(broker).run(intents)
    assert len(result.executions) == 1
    assert result.failures[0]["ts_code"] == "000002.SZ"


def test_review_positions_isolates_missing_strategy():
    position = Position(
        position_id="p1", strategy_id="unknown", sleeve_id="momentum",
        ts_code="000001.SZ", qty=100, entry_price=10.0, entry_date="20260102",
    )
    reviews = ReviewPositions(registry_with(GoodStrategy())).run([position], snapshot())
    assert reviews == []


def test_run_daily_cycle_composes_and_blocks_on_data():
    registry = registry_with(GoodStrategy())
    cycle = RunDailyCycle(
        market_data=MarketData(), registry=registry, broker=Broker(),
        ledger=Ledger(), clock=Clock(), notifier=None,
    )
    result = cycle.run("20260105")
    assert result.trade_date == "20260105"
    assert len(result.signals) == 1
    assert len(result.intents) == 1
    assert len(result.executions) == 1
    assert "交易循环" in result.report

    audit = build_data_audit("20260105", [], required=("realtime_price",))
    blocked = cycle.run("20260105", audit=audit)
    assert blocked.blocked_by_data is True
    assert blocked.intents == []


class TwoSignalStrategy(GoodStrategy):
    def generate_signals(self, snapshot, portfolio):
        return [
            Signal(
                strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
                action=SignalAction.BUY, as_of=snapshot.as_of, confidence=0.8,
                entry_price=10.0, stop_price=9.5, sleeve_id="momentum",
            ),
            Signal(
                strategy_id=self.metadata.strategy_id, ts_code="000002.SZ",
                action=SignalAction.BUY, as_of=snapshot.as_of, confidence=0.7,
                entry_price=10.0, stop_price=9.5, sleeve_id="momentum",
            ),
        ]


def test_sector_concentration_limits_second_signal():
    registry = registry_with(TwoSignalStrategy())
    batch = GenerateSignals(registry).run(snapshot(), portfolio())
    p = portfolio()
    p["sectors"] = {"000001.SZ": "银行", "000002.SZ": "银行"}
    result = AllocateCapital(registry, max_sector_positions=1).run(batch, p)
    assert len(result.intents) == 1
    assert any(r.reason == "max_sector_positions" for r in result.rejections)


class GapStrategy(GoodStrategy):
    def generate_signals(self, snapshot, portfolio):
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of,
            confidence=0.8, entry_price=10.0, stop_price=9.5,
            sleeve_id="momentum",
            evidence={"overnight_gap_risk_pct": 2.0},
        )]


def test_overnight_gap_reduces_size():
    registry = registry_with(GapStrategy())
    batch = GenerateSignals(registry).run(snapshot(), portfolio())
    result = AllocateCapital(registry).run(batch, portfolio())
    assert result.intents[0].qty == 9800


def test_portfolio_heat_limit():
    registry = registry_with(GoodStrategy())
    batch = GenerateSignals(registry).run(snapshot(), portfolio())
    held = Position(
        position_id="p1", strategy_id="other", sleeve_id="other",
        ts_code="000002.SZ", qty=60_000, entry_price=10.0,
        entry_date="20260102", stop_price=9.5,
    )
    p = portfolio(positions=[held])
    p["sectors"] = {"000001.SZ": "银行", "000002.SZ": "科技"}
    result = AllocateCapital(registry).run(batch, p)
    assert result.intents == []
    assert result.rejections[0].reason == "max_portfolio_heat"


def test_correlation_limit_rejects_high_corr_name():
    registry = registry_with(GoodStrategy())
    batch = GenerateSignals(registry).run(snapshot(), portfolio())
    held = Position(
        position_id="p1", strategy_id="other", sleeve_id="other",
        ts_code="000002.SZ", qty=100, entry_price=10.0, entry_date="20260102",
    )
    p = portfolio(positions=[held])
    p["correlations"] = {"000001.SZ|000002.SZ": 0.9}
    result = AllocateCapital(registry, max_correlated_positions=1).run(batch, p)
    assert result.intents == []
    assert result.rejections[0].reason == "max_correlated_positions"


def test_sleeve_budget_caps_cash():
    from dss.domain.models import Sleeve

    registry = registry_with(GoodStrategy())
    batch = GenerateSignals(registry).run(snapshot(), portfolio())
    sleeve = Sleeve(
        sleeve_id="momentum", strategy_id="good", capital_weight=0.2,
        nav=100_000.0, cash=15_000.0, risk_budget_pct=0.005, max_positions=3,
    )
    result = AllocateCapital(registry, sleeves={"momentum": sleeve}).run(batch, portfolio())
    assert result.intents == []
    assert result.rejections[0].reason == "cash_exhausted"


def test_regime_decision_scales_and_blocks():
    from dss.domain.regime import RegimeDecision, RegimeSnapshot

    snap = RegimeSnapshot(
        as_of="20260105", base_regime="downtrend", strategic_score=20,
        tactical_score=80, index_close=3600, ma5=3590, ma10=3600,
        ma20=3650, ma60=3750, ma120=3800, ma20_slope_pct=-0.8,
        breadth_today=0.965, breadth_ema5=0.7, breadth_ema10=0.5,
        breadth_thrust=False, volatility_pct=1.0, index_change_pct=0.5,
    )
    rebound = RegimeDecision(
        policy_name="momentum-v1", policy_version="1.0.0",
        base_regime="downtrend", label="rebound-tactical", allow_new=True,
        exposure_cap=0.20, size_multiplier=0.25, snapshot=snap,
    )
    cycle = RunDailyCycle(
        market_data=MarketData(), registry=registry_with(GoodStrategy()),
        broker=Broker(), ledger=Ledger(), clock=Clock(), notifier=None,
    )
    result = cycle.run("20260105", regime_decision=rebound)
    assert len(result.intents) == 1
    assert result.intents[0].qty == 2500

    blocked = RegimeDecision(
        policy_name="momentum-v1", policy_version="1.0.0",
        base_regime="crisis", label="crisis", allow_new=False,
        exposure_cap=0.1, size_multiplier=0.0, snapshot=snap,
    )
    result = cycle.run("20260105", regime_decision=blocked)
    assert result.intents == []
    assert any(f.get("error") == "blocked_by_regime" for f in result.failures)


def test_run_backtest_skeleton():
    cycle = RunDailyCycle(
        market_data=MarketData(), registry=registry_with(GoodStrategy()),
        broker=Broker(), ledger=Ledger(), clock=Clock(), notifier=None,
    )
    results = RunBacktest(cycle).run(["20260105", "20260106"])
    assert [r.trade_date for r in results] == ["20260105", "20260106"]
