import pandas as pd
import pytest

from dss.backtest.prepare import load_panel_from_warehouse
from dss.backtest.strategy_backtest import StrategyBacktestConfig, run_strategy_backtest
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import (
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)


class OneTradeStrategy:
    metadata = StrategyMetadata(
        strategy_id="backtest-fake", name="fake", horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.2},
    )

    def __init__(self):
        self.bought = False

    def build_universe(self, snapshot, portfolio):
        return ["000001.SZ"]

    def generate_signals(self, snapshot, portfolio):
        if self.bought:
            return []
        self.bought = True
        f = snapshot.features["000001.SZ"]
        return [Signal(
            strategy_id=self.metadata.strategy_id, ts_code="000001.SZ",
            action=SignalAction.BUY, as_of=snapshot.as_of, entry_price=f["close"],
            stop_price=f["close"] * 0.95, sleeve_id="test",
        )]

    def review_position(self, position, snapshot):
        f = snapshot.features.get(position.ts_code, {})
        if snapshot.trade_date > position.entry_date:
            return StrategyReview(
                strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
                as_of=snapshot.as_of, action=SignalAction.SELL, reason="NEXT_DAY",
                exit_price=f.get("close"),
            )
        return StrategyReview(
            strategy_id=self.metadata.strategy_id, ts_code=position.ts_code,
            as_of=snapshot.as_of, action=SignalAction.HOLD,
        )

    def plan_exit(self, position, snapshot):
        return None


def panel():
    rows = []
    for i, date in enumerate(["20260105", "20260106", "20260107"]):
        for code in ("000001.SZ", "000002.SZ"):
            close = 10.0 + i * 0.3 if code == "000001.SZ" else 20.0 + i * 0.1
            rows.append({
                "trade_date": date, "ts_code": code,
                "open": close, "high": close * 1.01, "low": close * 0.99,
                "close": close, "prev_close": close - 0.1, "vol": 100000,
                "amount": 1e8, "pct_chg": 1.0, "suspended": False,
                "name": code, "is_st": False, "total_mv": 1e10, "listed_days": 500,
                "is_limit_up": False, "is_one_word": False, "stale": False,
                "ma5": close, "ma10": close, "ma20": close, "ma60": close,
                "atr14": 0.2, "rsi6": 50, "rsi2": 50, "vol_ratio": 1.0,
                "vol_ma20": 100000, "amount_ma20": 1e8, "close_pos": 0.5,
                "prev_high": close, "high_20": close, "swing_low_10": close * 0.95,
                "bias20": 0.0, "boll_lower": close * 0.9, "ret_5d": 0.0, "ret_20d": 0.0,
                "in_earnings_window": False, "in_unlock_window": False,
                "earnings_ann_date": "", "unlock_date": "", "data_gap": "",
            })
    return pd.DataFrame(rows)


def test_strategy_backtest_buys_and_exits_t_plus_one():
    states = {d: {"strategic_score": 80, "regime": "uptrend", "breadth_today": 0.6, "data_complete": True}
              for d in ("20260105", "20260106", "20260107")}
    result = run_strategy_backtest(
        panel(), states, OneTradeStrategy(),
        start_date="20260105", end_date="20260107",
        config=StrategyBacktestConfig(initial_cash=100000, max_positions=2),
    )
    assert len(result.trades) == 1
    assert result.trades[0]["buy_date"] == "20260105"
    assert result.trades[0]["sell_date"] == "20260106"
    assert result.metrics["count"] == 1
    assert result.final_equity > 0
    assert result.metrics["days"] == 3 and result.metrics["held_days"] == 1
    assert result.metrics["longest_flat"] == 2
    assert result.metrics["total_costs"] > 0
    assert result.metrics["double_cost_net"] == pytest.approx(
        result.metrics["net_pnl"] - result.metrics["total_costs"])
    assert result.cost_stress_positive in (True, False)


def test_load_panel_from_warehouse(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    rows = []
    for i in range(25):
        rows.append({
            "trade_date": f"202601{i+1:02d}", "ts_code": "000001.SZ",
            "open": 10, "high": 10.5, "low": 9.8, "close": 10 + i * 0.01,
            "vol": 100000, "amount": 1e8, "pct_chg": 1.0,
        })
    wh.upsert_df("daily", pd.DataFrame(rows), ("trade_date", "ts_code"))
    p = load_panel_from_warehouse(wh, "20260120", "20260125", lookback_days=40)
    assert not p.empty
    assert p["trade_date"].min() >= "20260120"
    assert "ma20" in p.columns
