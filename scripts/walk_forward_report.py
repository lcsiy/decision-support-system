#!/usr/bin/env python3
"""3 年训练 + 1 年 walk-forward 报告；含 DSR/PBO/成本压力/门槛。"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.backtest.gates import check_live_gate
from dss.backtest.validation import (
    deflated_sharpe_ratio,
    probability_of_backtest_overfitting,
    sharpe_ratio,
    two_x_cost_stress,
)
from dss.performance.metrics import compute_trade_metrics


def load_reports(strategy: str, years):
    reports = {}
    for year in years:
        pattern = str(
            _PROJECT_ROOT / "data" / "reports" / f"backtest_{strategy}_{year}0101_{year}1231.json"
        )
        files = sorted(glob.glob(pattern))
        if files:
            reports[year] = json.loads(Path(files[-1]).read_text(encoding="utf-8"))
    return reports


def monthly_returns(strategy: str, years):
    import pandas as pd

    rows = []
    for year in years:
        report = load_reports(strategy, [year]).get(year)
        if not report:
            continue
        for trade in report.get("trades", []):
            rows.append({
                "month": str(trade["sell_date"])[:6],
                "pnl": float(trade["pnl_pct"]),
            })
    if not rows:
        return pd.Series(dtype=float)
    frame = pd.DataFrame(rows)
    return frame.groupby("month")["pnl"].sum()


def metrics_for(reports, years):
    pnls = []
    for year in years:
        report = reports.get(year)
        if report:
            pnls.extend(float(x) for x in report.get("trade_pnls", []))
    metrics = compute_trade_metrics(pnls, weight=1 / 3)
    stressed = compute_trade_metrics(two_x_cost_stress(pnls, 0.2), weight=1 / 3)
    dsr = deflated_sharpe_ratio(sharpe_ratio(pnls), len(pnls), trials=1) if pnls else 0.0
    return metrics, stressed, dsr


def main() -> int:
    parser = argparse.ArgumentParser(description="walk-forward 报告")
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--train-years", default="2022,2023,2024")
    parser.add_argument("--test-year", type=int, default=2025)
    parser.add_argument("--paper-weeks", type=int, default=0)
    args = parser.parse_args()

    train_years = [int(x) for x in args.train_years.split(",") if x.strip()]
    reports = load_reports(args.strategy, train_years + [args.test_year])
    train_metrics, train_stressed, train_dsr = metrics_for(reports, train_years)
    test_metrics, test_stressed, test_dsr = metrics_for(reports, [args.test_year])
    cost_ok = test_metrics["avg_pnl_pct"] > 0 and test_stressed["avg_pnl_pct"] > 0
    gate_ok, reasons = check_live_gate(
        {**test_metrics, "dsr": test_dsr, "cost_stress_positive": cost_ok},
        paper_weeks=args.paper_weeks,
    )

    version = args.strategy.rsplit("-", 1)[-1]  # v1 / v2
    strategies = [
        f"momentum-daily-{version}",
        f"trend-pullback-{version}",
        f"oversold-reversal-{version}",
    ]
    matrix = []
    for sid in strategies:
        rows = []
        for year in train_years + [args.test_year]:
            rep = load_reports(sid, [year]).get(year)
            rows.append(float(rep.get("metrics", {}).get("avg_pnl_pct", 0.0)) if rep else 0.0)
        matrix.append(rows)
    pbo = probability_of_backtest_overfitting(matrix, n_splits=2)
    correlation = None
    if args.strategy.startswith("oversold-reversal-"):
        import pandas as pd

        m = monthly_returns(f"momentum-daily-{version}", train_years + [args.test_year])
        o = monthly_returns(args.strategy, train_years + [args.test_year])
        both = pd.concat([m.rename("momentum"), o.rename("oversold")], axis=1).dropna()
        if len(both) > 2:
            correlation = round(float(both["momentum"].corr(both["oversold"])), 4)

    out = {
        "strategy": args.strategy,
        "train_years": train_years,
        "test_year": args.test_year,
        "train": {
            "metrics": train_metrics,
            "cost_stress_metrics": train_stressed,
            "dsr": train_dsr,
        },
        "test": {
            "metrics": test_metrics,
            "cost_stress_metrics": test_stressed,
            "dsr": test_dsr,
        },
        "pbo_strategy_selection": pbo,
        "momentum_correlation": correlation,
        "gate_ok": gate_ok,
        "gate_reasons": list(reasons),
    }
    out_path = _PROJECT_ROOT / "data" / "reports" / f"walk_forward_{args.strategy}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"WROTE {out_path}")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
