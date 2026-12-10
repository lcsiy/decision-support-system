from dss.backtest.paper import PaperConfig, PaperSession, deviation_report


def test_paper_session_and_deviation():
    session = PaperSession(PaperConfig(initial_cash=100_000))
    session.update_quotes("20260105", {
        "000001.SZ": {"price": 10.0, "pre_close": 10.0, "volume": 10000},
    })
    fill = session.buy("20260105", "000001.SZ", 1000, stop_price=9.5)
    assert fill.ok is True
    snap = session.snapshot()
    assert snap["positions"]["000001.SZ"]["qty"] == 1000
    assert snap["equity"] > 0

    report = deviation_report(
        {"avg_pnl_pct": 0.5, "win_rate": 60, "max_drawdown_pct": -5, "count": 10},
        {"avg_pnl_pct": 0.8, "win_rate": 59.5, "max_drawdown_pct": -5.5, "count": 9},
        tolerance_pct=1.0,
    )
    assert report["within_tolerance"] is True
    assert report["deltas"]["avg_pnl_pct"] == 0.3

    bad = deviation_report(
        {"avg_pnl_pct": 0.5, "win_rate": 60, "max_drawdown_pct": -5, "count": 10},
        {"avg_pnl_pct": -2.0, "win_rate": 30, "max_drawdown_pct": -15, "count": 9},
        tolerance_pct=1.0,
    )
    assert bad["within_tolerance"] is False
    assert set(bad["breaches"]) == {"avg_pnl_pct", "win_rate", "max_drawdown_pct"}
