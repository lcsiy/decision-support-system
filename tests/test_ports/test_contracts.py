from typing import Any, Dict, List, Optional, Sequence, Tuple

from dss.data_layer.data_status import DataStatus
from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    OrderIntent,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
    Trade,
)
from dss.ports import (
    BrokerPort,
    CalendarPort,
    ClockPort,
    LedgerPort,
    LLMPort,
    MarketDataPort,
    NotifierPort,
    Strategy,
    StrategyRepository,
)


class FakeMarketData:
    def snapshot(self, trade_date: str, as_of: str, codes: Optional[Sequence[str]] = None) -> MarketSnapshot:
        bar = Bar(trade_date=trade_date, open=1, high=2, low=0.5, close=1.5)
        return MarketSnapshot(as_of=as_of, trade_date=trade_date, source="fake", adjustment="none", is_intraday=False, bars=(bar,))

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        return {code: {"price": 10.0, "pre_close": 9.5} for code in codes}

    def realtime_breadth(self, trade_date: str, codes: Optional[Sequence[str]] = None, min_coverage: int = 1000) -> Tuple[float, DataStatus]:
        return 0.6, DataStatus("realtime_breadth", trade_date, "fake", coverage=min_coverage)

    def daily_history(self, ts_code: str, start_date: str, end_date: str) -> List[Bar]:
        return [Bar(trade_date=end_date, open=1, high=2, low=0.5, close=1.5)]


class FakeBroker:
    def submit(self, intent: OrderIntent) -> str:
        return "order-1"

    def cancel(self, order_id: str) -> bool:
        return order_id == "order-1"

    def positions(self) -> List[Position]:
        return []


class FakeLedger:
    def record_fill(self, trade: Trade) -> None:
        self.last_trade = trade

    def positions(self) -> List[Position]:
        return []

    def equity(self) -> float:
        return 100000.0


class FakeClock:
    def now_iso(self) -> str:
        return "2026-01-05T14:30:00"

    def today(self) -> str:
        return "20260105"


class FakeCalendar:
    def is_open(self, trade_date: str) -> bool:
        return trade_date == "20260105"

    def prev_open(self, trade_date: str) -> str:
        return "20260102"

    def next_open(self, trade_date: str) -> str:
        return "20260106"


class FakeStrategy:
    metadata = StrategyMetadata(
        strategy_id="contract-fake",
        name="Contract Fake",
        horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2,
        max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
    )

    def build_universe(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[str]:
        return ["000001.SZ"]

    def generate_signals(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> List[Signal]:
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of,
        )]

    def review_position(self, position: Position, snapshot: MarketSnapshot) -> StrategyReview:
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.HOLD,
        )

    def plan_exit(self, position: Position, snapshot: MarketSnapshot):
        return None


class FakeRepository:
    def __init__(self):
        self.strategy = FakeStrategy()

    def get(self, strategy_id: str):
        return self.strategy

    def all(self):
        return [self.strategy]

    def enabled(self):
        return [self.strategy]


class FakeLLM:
    def annotate(self, context: Dict[str, Any]) -> Dict[str, Any]:
        return {"note": "fake", "context_keys": sorted(context)}


class FakeNotifier:
    def send(self, text: str) -> bool:
        self.last = text
        return bool(text)


def test_fakes_satisfy_ports():
    assert isinstance(FakeMarketData(), MarketDataPort)
    assert isinstance(FakeBroker(), BrokerPort)
    assert isinstance(FakeLedger(), LedgerPort)
    assert isinstance(FakeClock(), ClockPort)
    assert isinstance(FakeCalendar(), CalendarPort)
    assert isinstance(FakeStrategy(), Strategy)
    assert isinstance(FakeRepository(), StrategyRepository)
    assert isinstance(FakeLLM(), LLMPort)
    assert isinstance(FakeNotifier(), NotifierPort)


def test_contract_behaviors():
    md = FakeMarketData()
    snap = md.snapshot("20260105", "2026-01-05T14:30:00")
    assert snap.latest.close == 1.5
    assert md.realtime_breadth("20260105")[1].fallback_allowed is False

    strategy = FakeStrategy()
    assert strategy.review_position(Position(
        position_id="p1", strategy_id="contract-fake", sleeve_id="momentum",
        ts_code="000001.SZ", qty=100, entry_price=10, entry_date="20260102",
    ), snap).action == SignalAction.HOLD

    trade = Trade(
        trade_id="t1", position_id="p1", strategy_id="contract-fake",
        sleeve_id="momentum", ts_code="000001.SZ", side="buy",
        price=10.0, qty=100, trade_date="20260105",
    )
    ledger = FakeLedger()
    ledger.record_fill(trade)
    assert ledger.last_trade.trade_id == "t1"
