import pytest

from dss.backtest.portfolio import SleeveBacktest, run_portfolio_backtest
from dss.backtest.validation import (
    TrialRegistry,
    deflated_sharpe_ratio,
    family_wise_bonferroni,
    probability_of_backtest_overfitting,
    sharpe_ratio,
    two_x_cost_stress,
)


def test_portfolio_backtest_reconciles_and_per_sleeve():
    result = run_portfolio_backtest(
        [
            SleeveBacktest("momentum", 0.4, (10.0, -5.0, 2.0)),
            SleeveBacktest("oversold", 0.2, (5.0, -2.0)),
        ],
        initial_nav=1_000_000,
    )
    assert set(result.per_sleeve_metrics) == {"momentum", "oversold"}
    assert result.combined_metrics["count"] == 5
    ok, delta = result.reconcile()
    assert ok is True
    assert delta == pytest.approx(0.0)
    assert result.account_cash == pytest.approx(400_000)


def test_weights_over_100_rejected():
    with pytest.raises(ValueError):
        run_portfolio_backtest(
            [SleeveBacktest("a", 0.7), SleeveBacktest("b", 0.7)], 1_000_000,
        )


def test_dsr_pbo_and_family_wise():
    pnls = [1.0, -0.5, 0.8, 0.2, -0.1, 0.5, 0.3, -0.2, 0.4, 0.1]
    sharpe = sharpe_ratio(pnls)
    assert sharpe > 0
    assert 0 < deflated_sharpe_ratio(sharpe, len(pnls), trials=10) < 1
    assert deflated_sharpe_ratio(sharpe, len(pnls), trials=1000) <= deflated_sharpe_ratio(sharpe, len(pnls), trials=10)

    matrix = [
        [1, 2, 3, 4, 5, 6, 7, 8],
        [3, 2, 1, 0, -1, -2, -3, -4],
        [0, 1, 0, 1, 0, 1, 0, 1],
    ]
    pbo = probability_of_backtest_overfitting(matrix, n_splits=4)
    assert 0 <= pbo <= 1

    adjusted = family_wise_bonferroni([0.001, 0.02, 0.5], alpha=0.05)
    assert adjusted[0][1] is True
    assert adjusted[1][1] is False


def test_two_x_cost_stress_turns_negative():
    stressed = two_x_cost_stress([0.5, 0.4, 0.3], extra_cost_pct=0.2)
    assert stressed == pytest.approx([0.3, 0.2, 0.1])
    worse = two_x_cost_stress([0.1, 0.05], extra_cost_pct=0.2)
    assert all(x < 0 for x in worse)


def test_trial_registry_reports_all_not_only_best():
    registry = TrialRegistry()
    registry.add(
        "a", {"fast": 5}, 1.2, 0.01,
        train_metrics={"avg_pnl_pct": 0.3}, test_metrics={"avg_pnl_pct": 0.1},
        dsr=0.98, pbo=0.2, mfe_pct=5.0, mae_pct=-3.0, conclusion="candidate",
    )
    registry.add("b", {"fast": 10}, 0.8, 0.20)
    report = registry.report()
    assert report["count"] == 2
    assert {t["name"] for t in report["trials"]} == {"a", "b"}
    assert report["trials"][0]["dsr"] == 0.98
    assert report["trials"][0]["conclusion"] == "candidate"
    assert len(report["family_wise"]) == 2
