import pandas as pd
import pytest

from dss.bootstrap import build_platform
from dss.data_layer.trading_calendar import TradeCalendar
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import (
    Bar,
    Horizon,
    MarketSnapshot,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)
from dss.kernel.registry import StrategyRegistry


class Strategy:
    def __init__(self):
        self.metadata = StrategyMetadata(
            strategy_id="platform-fake", name="platform fake",
            horizon=Horizon.SHORT_1_2D, capital_weight=0.2, max_hold_days=2,
            risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.2},
        )

    def build_universe(self, snapshot, portfolio):
        return ["000001.SZ"]

    def generate_signals(self, snapshot, portfolio):
        return [Signal(
            strategy_id="platform-fake", ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of, confidence=0.8,
            entry_price=10.0, stop_price=9.5, sleeve_id="momentum",
        )]

    def review_position(self, position, snapshot):
        return StrategyReview(
            strategy_id="platform-fake", ts_code=position.ts_code,
            as_of=snapshot.as_of,
        )

    def plan_exit(self, position, snapshot):
        return None


class StaticMarketData:
    def snapshot(self, trade_date, as_of, codes=None):
        bar = Bar(trade_date=trade_date, open=10, high=10.5, low=9.9, close=10.0)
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


def seed_warehouse(path):
    wh = Warehouse(path)
    wh.upsert_df("daily", pd.DataFrame([{
        "trade_date": "20260105", "ts_code": "000001.SZ",
        "open": 10.0, "high": 10.5, "low": 9.9, "close": 10.0,
        "vol": 10000, "amount": 100000.0, "pct_chg": 1.0,
    }]), ("trade_date", "ts_code"))
    return wh


def calendar():
    return TradeCalendar(days={"20260105": True, "20260106": True})


def registry():
    r = StrategyRegistry()
    r.register(Strategy())
    return r


def test_backtest_and_paper_share_strategy_code(tmp_path):
    wh = seed_warehouse(tmp_path / "market.db")
    backtest = build_platform(
        "backtest", registry(), calendar(),
        warehouse=wh, db_path=tmp_path / "bt.db", initial_equity=1_000_000.0,
    )
    result = backtest.kernel.run_once("20260105")
    assert len(result["signals"]) == 1
    assert len(result["intents"]) == 1
    assert len(result["executions"]) == 1

    paper = build_platform(
        "paper", registry(), calendar(),
        market_data=StaticMarketData(),
        db_path=tmp_path / "paper.db", initial_equity=1_000_000.0,
    )
    paper_result = paper.kernel.run_once("20260105")
    assert len(paper_result["intents"]) == 1
    assert len(paper_result["executions"]) == 1


def test_off_and_shadow_do_not_submit(tmp_path):
    for mode in ("off", "shadow"):
        platform = build_platform(
            mode, registry(), calendar(),
            market_data=StaticMarketData(),
            db_path=tmp_path / f"{mode}.db", initial_equity=1_000_000.0,
        )
        result = platform.kernel.run_once("20260105")
        assert len(result["intents"]) == 1
        assert result["executions"] == []
        cycle = platform.daily_cycle.run("20260105")
        assert len(cycle.intents) == 1
        assert cycle.executions == []


def test_kernel_respects_account_kill_switch(tmp_path):
    from dss.domain.kill_switch import KillMode, KillScope, KillSwitchRegistry

    ks = KillSwitchRegistry()
    ks.trigger(KillScope.ACCOUNT, "account", KillMode.HALT, "测试")
    platform = build_platform(
        "paper", registry(), calendar(),
        market_data=StaticMarketData(),
        db_path=tmp_path / "kill.db", initial_equity=1_000_000.0,
        kill_switch=ks,
    )
    result = platform.kernel.run_once("20260105")
    assert result["intents"] == []
    assert result["executions"] == []
    assert any(f["stage"] == "kill_switch" for f in result["failures"])


def test_live_mode_fails_closed(tmp_path):
    with pytest.raises(NotImplementedError):
        build_platform(
            "live", registry(), calendar(),
            market_data=StaticMarketData(),
            db_path=tmp_path / "live.db", initial_equity=1_000_000.0,
        )
