import pytest

from dss.application.use_cases import RunDailyCycle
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
from dss.ledger.fees import FeeModel


class Clock:
    def now_iso(self):
        return "2026-01-05T14:30:00"

    def today(self):
        return "20260105"


class Ledger:
    def equity(self):
        return 1_000_000.0

    def cash(self):
        return 1_000_000.0

    def positions(self):
        return []

    def record_fill(self, trade):
        pass


class Broker:
    def __init__(self):
        self.submitted = []

    def submit(self, intent):
        self.submitted.append(intent)
        return f"ord-{intent.intent_id}"

    def cancel(self, order_id):
        return True

    def positions(self):
        return []


class MarketData:
    def snapshot(self, trade_date, as_of, codes=None):
        bar = Bar(trade_date=trade_date, open=10, high=11, low=9.9, close=10.5)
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


def meta(sid="contract-v1"):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
        universe_policy={"boards": ["main"]},
    )


class ContractStrategy:
    metadata = meta()

    def build_universe(self, snapshot, portfolio):
        return ["000001.SZ", "000002.SZ"]

    def generate_signals(self, snapshot, portfolio):
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of, confidence=0.7,
            entry_price=10.0, stop_price=9.5, sleeve_id="momentum",
        )]

    def review_position(self, position, snapshot):
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.HOLD,
        )

    def plan_exit(self, position, snapshot):
        return None


def snapshot():
    return MarketData().snapshot("20260105", "2026-01-05T14:30:00")


def assert_strategy_contract(strategy):
    metadata = strategy.metadata
    assert metadata.strategy_id
    assert isinstance(metadata.horizon, Horizon)
    universe = strategy.build_universe(snapshot(), {"positions": [], "equity": 1})
    assert isinstance(universe, list) and all(isinstance(c, str) for c in universe)

    signals = strategy.generate_signals(snapshot(), {"positions": [], "equity": 1})
    for signal in signals:
        assert signal.strategy_id == metadata.strategy_id
        assert signal.as_of == snapshot().as_of
        assert isinstance(signal.action, SignalAction)
        if signal.action is SignalAction.BUY:
            assert signal.ts_code in universe
            assert signal.stop_price is not None and signal.entry_price is not None

    position = Position(
        position_id="p1", strategy_id=metadata.strategy_id, sleeve_id="momentum",
        ts_code="000001.SZ", qty=100, entry_price=10.0, entry_date="20260102",
    )
    review = strategy.review_position(position, snapshot())
    assert isinstance(review, StrategyReview)
    assert review.strategy_id == metadata.strategy_id
    assert review.ts_code == position.ts_code


def test_strategy_contract_good_strategy():
    assert_strategy_contract(ContractStrategy())


def test_strategy_contract_failure_cases():
    class BadSignal(ContractStrategy):
        def generate_signals(self, snapshot, portfolio):
            return [Signal(
                strategy_id="other-strategy", ts_code="000001.SZ",
                action=SignalAction.BUY, as_of=snapshot.as_of,
                entry_price=10.0, stop_price=9.5,
            )]

    with pytest.raises(AssertionError):
        assert_strategy_contract(BadSignal())


def test_strategy_runs_through_cycle_and_fees():
    registry = StrategyRegistry()
    registry.register(ContractStrategy())
    broker = Broker()
    cycle = RunDailyCycle(
        market_data=MarketData(), registry=registry, broker=broker,
        ledger=Ledger(), clock=Clock(), notifier=None,
    )
    result = cycle.run("20260105")
    assert result.signals[0].strategy_id == "contract-v1"
    assert result.intents[0].strategy_id == "contract-v1"
    assert broker.submitted[0].intent_id == result.intents[0].intent_id
    assert "contract-v1" not in result.report  # 报告只给聚合，不给策略内部状态

    fees = FeeModel().net_pnl(10.0, 11.0, 1000)
    assert fees["net_pnl"] < fees["gross_pnl"]
    assert fees["net_pnl"] == pytest.approx(fees["gross_pnl"] - fees["total_fees"])


def test_t_plus_one_contract(tmp_path):
    from dss.ledger.db import init_db
    from dss.ledger.execution import can_sell_position, open_position

    conn = init_db(tmp_path / "ledger.db")
    pid = open_position(
        conn, "000001.SZ", "20260105", 10.0, 100,
        strategy_id="contract-v1", sleeve_id="momentum",
    )
    assert can_sell_position(conn, pid, "20260105")[0] is False
    assert can_sell_position(conn, pid, "20260106")[0] is True
    conn.close()
