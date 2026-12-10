#!/usr/bin/env python3
"""合并多个年度回测报告，计算 3 年合并指标/DSR/成本压力/门槛。"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.backtest.gates import check_live_gate
from dss.backtest.validation import (
    deflated_sharpe_ratio,
    sharpe_ratio,
    two_x_cost_stress,
)
from dss.performance.metrics import compute_trade_metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="合并年度回测报告")
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--pattern", default=None)
    parser.add_argument("--paper-weeks", type=int, default=0)
    args = parser.parse_args()

    pattern = args.pattern or str(
        _PROJECT_ROOT / "data" / "reports" / f"backtest_{args.strategy}_*.json"
    )
    files = sorted(glob.glob(pattern))
    if not files:
        print(f"没有匹配报告: {pattern}")
        return 2

    pnls = []
    sources = []
    for path in files:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
        if report.get("strategy") != args.strategy:
            continue
        pnls.extend(float(x) for x in report.get("trade_pnls", []))
        sources.append(Path(path).name)
    if not pnls:
        print("报告中没有 trade_pnls")
        return 2

    metrics = compute_trade_metrics(pnls, weight=1 / 3)
    stressed = compute_trade_metrics(two_x_cost_stress(pnls, 0.2), weight=1 / 3)
    dsr = deflated_sharpe_ratio(sharpe_ratio(pnls), len(pnls), trials=max(1, len(files)))
    cost_ok = metrics["avg_pnl_pct"] > 0 and stressed["avg_pnl_pct"] > 0
    gate_ok, reasons = check_live_gate(
        {**metrics, "dsr": dsr, "cost_stress_positive": cost_ok},
        paper_weeks=args.paper_weeks,
    )
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "strategy": args.strategy,
        "sources": sources,
        "trade_count": len(pnls),
        "metrics": metrics,
        "dsr": dsr,
        "cost_stress_metrics": stressed,
        "cost_stress_positive": cost_ok,
        "gate_ok": gate_ok,
        "gate_reasons": list(reasons),
    }
    path = _PROJECT_ROOT / "data" / "reports" / f"backtest_{args.strategy}_aggregate.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"WROTE {path}")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
