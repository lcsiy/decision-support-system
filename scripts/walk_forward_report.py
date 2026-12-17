#!/usr/bin/env python3
"""3 年训练 + 1 年 walk-forward 报告；含 DSR/PBO/成本压力/门槛。"""

from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.backtest.gates import check_live_gate, assess_evidence
from dss.backtest.validation import (
    deflated_sharpe_ratio,
    probability_of_backtest_overfitting,
    sharpe_ratio,
    two_x_cost_stress,
)
from dss.performance.metrics import compute_trade_metrics
from dss.kernel.config import config_hash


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


def metrics_for(reports, years, trials):
    pnls = []
    for year in years:
        report = reports.get(year)
        if report:
            pnls.extend(float(x) for x in report.get("trade_pnls", []))
    metrics = compute_trade_metrics(pnls, weight=1 / 3)
    if len(years) == 1 and years[0] in reports:
        recorded = reports[years[0]].get("metrics", {})
        for key in ("net_pnl", "days", "held_days", "longest_flat", "max_drawdown_pct", "market_complete",
                    "avg_exposure_pct", "total_costs", "double_cost_net", "return_pct", "run_id"):
            if key in recorded:
                metrics[key] = recorded[key]
    stressed = compute_trade_metrics(two_x_cost_stress(pnls, 0.2), weight=1 / 3)
    dsr = deflated_sharpe_ratio(sharpe_ratio(pnls), len(pnls), trials=trials) if pnls else 0.0
    return metrics, stressed, dsr


def portfolio_id(run_id):
    """年度对照沿用已登记组合的验证身份，不借用其他资金配置下的策略贡献。"""
    if not re.fullmatch(r"[a-f0-9]{64}", run_id or ""):
        return None
    root = _PROJECT_ROOT/"data/validation"
    path = root/"references"/(run_id+".json")
    if not path.exists():
        return run_id
    reference = json.loads(path.read_text())
    if reference.get("run_id") != run_id:
        return None
    validation = reference.get("validation")
    if not validation and (root/"continuity.json").exists():
        proof = json.loads((root/"continuity.json").read_text())
        row = proof.get("runs", {}).get(run_id)
        if row and row.get("reference") == config_hash(reference) and row.get("trace") == proof.get("trace"):
            validation = proof.get("validation")
    if not validation:
        return run_id
    key = validation.get("portfolio")
    return key if key == config_hash(validation.get("components")) else None


def forward_evidence(run_id, test_year):
    """只认同版本、在年度复核之后开始的首段预登记观察，不能挑表现最好的区间。"""
    if not re.fullmatch(r"[a-f0-9]{64}", run_id or ""):
        return None
    directory = _PROJECT_ROOT/"data/validation/forward"/run_id
    for path in sorted(directory.glob("*.json")):
        record = json.loads(path.read_text())
        if record.get("start", "") <= f"{test_year}1231":
            continue
        if (record.get("run_id") != run_id or not record.get("registered_before_start")
                or record.get("status") != "已收集" or record.get("mixed") or record.get("days") != 60):
            return None
        return record.get("out_of_sample_positive")
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="walk-forward 报告")
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--train-years", default="2022,2023,2024")
    parser.add_argument("--test-year", type=int, default=2025)
    parser.add_argument("--paper-weeks", type=int, default=0)
    parser.add_argument("--family", nargs="+", help="参与本次选择的同族策略，含被淘汰方案")
    args = parser.parse_args()

    train_years = [int(x) for x in args.train_years.split(",") if x.strip()]
    if len(set(train_years)) != len(train_years) or max(train_years) >= args.test_year:
        parser.error("训练年度必须唯一且全部早于测试年度")
    years = train_years + [args.test_year]
    family = sorted({args.strategy, *(args.family or [])})
    records = {sid: load_reports(sid, years) for sid in family}
    reports = records[args.strategy]
    complete = all(y in data and "avg_pnl_pct" in data[y].get("metrics", {})
                   for data in records.values() for y in years)
    matrix = [[data[y]["metrics"]["avg_pnl_pct"] for y in years]
              for data in records.values()] if complete else []
    pbo = probability_of_backtest_overfitting(matrix, n_splits=2)
    train_metrics, train_stressed, train_dsr = metrics_for(reports, train_years, len(family))
    test_metrics, test_stressed, test_dsr = metrics_for(reports, [args.test_year], len(family))
    cost_ok = reports.get(args.test_year, {}).get("cost_stress_positive") if "double_cost_net" in test_metrics else None
    # 年度历史复核可以否决方案。正收益仍须有独立登记的样本外证据。
    key = portfolio_id(test_metrics.get("run_id"))
    stable = complete and len(train_years) >= 3 and key and all(
        portfolio_id(reports[y]["metrics"].get("run_id")) == key for y in train_years)
    evidence = {**test_metrics, "dsr": test_dsr if stable else None, "pbo": pbo if stable else None,
                "cost_stress_positive": cost_ok}
    if stable:
        evidence["out_of_sample_positive"] = forward_evidence(key, args.test_year)
    gate_ok, reasons = check_live_gate(evidence, paper_weeks=args.paper_weeks)

    version = args.strategy.rsplit("-", 1)[-1]  # v1 / v2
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
        "trial_family": family,
        "pbo_strategy_selection": pbo,
        "momentum_correlation": correlation,
        "gate_ok": gate_ok,
        "assessment": assess_evidence(evidence, paper_weeks=args.paper_weeks),
        "gate_reasons": list(reasons),
    }
    out_path = _PROJECT_ROOT / "data" / "reports" / f"walk_forward_{args.strategy}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"WROTE {out_path}")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
