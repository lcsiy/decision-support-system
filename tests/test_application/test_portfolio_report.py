import pytest

from dss.application.portfolio_report import (
    PortfolioSnapshot,
    SleeveSnapshot,
    build_portfolio_report,
    snapshot_from_sleeves,
)


def test_combined_nav_reconciles():
    snap = PortfolioSnapshot(
        sleeves=(
            SleeveSnapshot("momentum", 360_000, 100_000, 260_000, 2),
            SleeveSnapshot("oversold", 360_000, 360_000, 0, 0),
        ),
        account_cash=280_000,
    )
    ok, delta = snap.reconcile()
    assert ok is True
    assert delta == pytest.approx(0.0)
    report = build_portfolio_report(snap)
    assert "合并净值: 1,000,000.00" in report
    assert "对账: OK" in report
    assert "momentum" in report and "oversold" in report


def test_snapshot_from_sleeves_and_mismatch():
    snap = snapshot_from_sleeves(
        [
            {"sleeve_id": "a", "cash": 100, "positions_value": 50},
            {"sleeve_id": "b", "nav": 200, "cash": 200},
        ],
        account_cash=50,
    )
    assert snap.sleeves[0].nav == 150
    assert snap.combined_nav == 400
    assert snap.reconcile()[0] is True
