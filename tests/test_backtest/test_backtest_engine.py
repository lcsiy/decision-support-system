import pytest

from dss.backtest.broker import SimBroker
from dss.backtest.data import PointInTimeStore
from dss.backtest.engine import BacktestConfig, run_backtest
from dss.backtest.gates import LiveGateConfig, check_live_gate
from dss.backtest.walk_forward import parameter_grid, split_dates, walk_forward_select
from dss.data_layer.trading_calendar import TradeCalendar


def bars():
    rows = [
        ("20260105", 10.0, 10.0, 10000),
        ("20260106", 9.4, 10.0, 10000),
        ("20260107", 9.9, 9.4, 10000),
        ("20260108", 10.2, 9.9, 10000),
    ]
    return [{
        "trade_date": d, "open": c, "high": c, "low": c, "close": c,
        "pre_close": pc, "volume": v, "amount": c * v,
    } for d, c, pc, v in rows]


def calendar():
    return TradeCalendar(days={d: True for d in ["20260105", "20260106", "20260107", "20260108"]})


def test_store_no_lookahead():
    store = PointInTimeStore({"000001.SZ": bars()})
    assert store.bar("000001.SZ", "20260105")["close"] == 10.0
    history = store.history("000001.SZ", "20260106")
    assert [b["trade_date"] for b in history] == ["20260105", "20260106"]
    store.assert_no_lookahead("000001.SZ", "20260106")


def test_backtest_stop_loss_and_fees():
    store = PointInTimeStore({"000001.SZ": bars()})

    def strategy(date, bars_on_date, broker):
        if date == "20260105" and not broker.positions:
            return [{"ts_code": "000001.SZ", "qty": 1000}]
        return []

    result = run_backtest(
        store, strategy, start_date="20260105", end_date="20260108",
        calendar=calendar(), config=BacktestConfig(initial_cash=100_000, stop_loss_pct=0.05),
    )
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade["reason"] == "STOP_LOSS"
    assert trade["sell_date"] == "20260106"
    assert trade["pnl"] < 0
    assert trade["fees"] > 0
    assert result.metrics["count"] == 1


def test_broker_t_plus_one_and_limits():
    broker = SimBroker(100_000)
    buy = broker.buy("20260105", "000001.SZ", 10.0, 10.0, 1000, stop_price=9.5)
    assert buy.ok is True
    same_day = broker.sell("20260105", "000001.SZ", 10.2, 10.0)
    assert same_day.ok is False and "T+1" in same_day.reason

    # 涨停无法买入
    limit_up = broker.buy("20260106", "000002.SZ", 11.0, 10.0, 1000, stop_price=10.45)
    assert limit_up.ok is False and "涨停" in limit_up.reason

    # 跌停无法卖出
    limit_down = broker.sell("20260106", "000001.SZ", 9.0, 10.0)
    assert limit_down.ok is False and "跌停" in limit_down.reason
    # 停牌无法卖出
    suspended = broker.sell("20260107", "000001.SZ", 10.0, 10.0, suspended=True)
    assert suspended.ok is False and "停牌" in suspended.reason
    # 次日可卖
    sell = broker.sell("20260107", "000001.SZ", 10.1, 9.0)
    assert sell.ok is True and sell.trade is not None


def test_gate_rejects_small_sample_and_negative_expectancy():
    ok, reasons = check_live_gate({"count": 26, "avg_pnl_pct": 1.0, "max_drawdown_pct": -5, "t_stat": 3}, paper_weeks=8)
    assert ok is False and any("样本" in r for r in reasons)

    ok, reasons = check_live_gate({"count": 120, "avg_pnl_pct": -0.1, "max_drawdown_pct": -10, "t_stat": 2.5}, paper_weeks=8)
    assert ok is False and any("期望" in r for r in reasons)

    ok, reasons = check_live_gate({"count": 120, "avg_pnl_pct": 0.2, "max_drawdown_pct": -10, "t_stat": 2.5,
            "net_pnl": 500, "dsr": .98, "pbo": .3, "days": 200, "held_days": 180, "longest_flat": 3,
            "cost_stress_positive": True, "out_of_sample_positive": True}, paper_weeks=8)
    assert ok is True, reasons


def test_gate_rejects_low_dsr_high_pbo_and_cost_stress():
    ok, reasons = check_live_gate(
        {"count": 120, "avg_pnl_pct": 0.2, "max_drawdown_pct": -10,
         "t_stat": 2.5, "dsr": 0.80, "pbo": 0.70, "cost_stress_positive": False},
        paper_weeks=8,
    )
    assert ok is False
    assert any("DSR" in r for r in reasons)
    assert any("PBO" in r for r in reasons)
    assert any("成本" in r for r in reasons)


def test_portfolio_gate_requires_every_strategy():
    from dss.backtest.gates import check_portfolio_gate

    good = {"count": 120, "avg_pnl_pct": 0.2, "max_drawdown_pct": -10, "t_stat": 2.5,
            "net_pnl": 500, "dsr": .98, "pbo": .3, "days": 200, "held_days": 180, "longest_flat": 3,
            "cost_stress_positive": True, "out_of_sample_positive": True}
    bad = {"count": 20, "avg_pnl_pct": -0.1, "max_drawdown_pct": -20, "t_stat": 0.5}
    ok, reasons = check_portfolio_gate({"a": good, "b": bad}, paper_weeks=8)
    assert ok is False
    assert reasons["b"]
    assert reasons["a"] == ()


def test_walk_forward_uses_train_only():
    dates = [f"202601{i:02d}" for i in range(1, 21)]
    splits = split_dates(dates, 0.6, 0.2)
    assert len(splits["train"]) == 12
    assert len(splits["validate"]) == 4
    assert len(splits["test"]) == 4

    grid = parameter_grid({"stop": [0.03, 0.05], "hold": [5, 10]})
    assert len(grid) == 4

    def train_fn(days, param):
        return -abs(param["stop"] - 0.05) + param["hold"] / 100

    def validate_fn(days, param):
        return 1.0

    result = walk_forward_select(dates, {"stop": [0.03, 0.05], "hold": [5, 10]}, train_fn, validate_fn)
    assert result["best"]["param"] == {"stop": 0.05, "hold": 10}
    assert result["validate_score"] == 1.0
    assert set(result["splits"]["train"]).isdisjoint(result["splits"]["validate"])
