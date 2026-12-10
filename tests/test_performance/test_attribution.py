from dss.performance.attribution import (
    attribution_by_hold_days,
    attribution_by_month,
    attribution_by_score,
    attribution_by_sleeve,
    attribution_by_stock,
    attribution_by_strategy,
    cost_breakdown,
)


def trades():
    return [
        {"ts_code": "000001.SZ", "sell_date": "20260110", "pnl_pct": 10.0, "buy_composite_score": 100, "hold_days": 0, "strategy_id": "momentum-daily-v1", "sleeve_id": "momentum", "fees": 5, "slippage": 1},
        {"ts_code": "000001.SZ", "sell_date": "20260120", "pnl_pct": -5.0, "buy_composite_score": 90, "hold_days": 3, "strategy_id": "momentum-daily-v1", "sleeve_id": "momentum", "fees": 6, "slippage": 2},
        {"ts_code": "000002.SZ", "sell_date": "20260201", "pnl_pct": 2.0, "buy_composite_score": 85, "hold_days": 8, "strategy_id": "trend-pullback-v1", "sleeve_id": "trend", "fees": 7, "slippage": 3},
    ]


def test_attribution_groups():
    by_stock = attribution_by_stock(trades())
    assert by_stock["000001.SZ"]["count"] == 2
    assert by_stock["000001.SZ"]["sum_pnl_pct"] == 5.0

    by_month = attribution_by_month(trades())
    assert by_month["202601"]["sum_pnl_pct"] == 5.0
    assert by_month["202602"]["sum_pnl_pct"] == 2.0

    by_score = attribution_by_score(trades())
    assert by_score["95-100"]["avg_pnl_pct"] == 10.0
    assert by_score["90-95"]["avg_pnl_pct"] == -5.0

    by_hold = attribution_by_hold_days(trades())
    assert by_hold["0-1"]["count"] == 1
    assert by_hold["8+"]["count"] == 1

    by_strategy = attribution_by_strategy(trades())
    assert by_strategy["momentum-daily-v1"]["count"] == 2
    assert by_strategy["trend-pullback-v1"]["sum_pnl_pct"] == 2.0

    by_sleeve = attribution_by_sleeve(trades())
    assert by_sleeve["momentum"]["sum_pnl_pct"] == 5.0

    costs = cost_breakdown(trades())
    assert costs == {"fees": 18, "slippage": 6, "total": 24}
