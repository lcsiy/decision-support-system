#!/usr/bin/env python3
"""横截面反转组合研究：每 5 日等权持有低流动性超跌组，扣往返成本。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import numpy as np
import pandas as pd

from dss.backtest.prepare import load_panel_from_warehouse
from dss.config import Config
from dss.data_layer.warehouse import Warehouse
from dss.performance.metrics import compute_trade_metrics


def run(panel: pd.DataFrame, top_n: int, hold: int, cost_pct: float) -> dict:
    panel = panel.sort_values(["trade_date", "ts_code"])
    dates = sorted(panel["trade_date"].astype(str).unique())
    close = panel.pivot(index="trade_date", columns="ts_code", values="close")
    close.index = close.index.astype(str)
    features = {d: g for d, g in panel.groupby("trade_date", sort=True)}
    period_returns = []
    benchmark = []
    picks_log = []
    idx = 0
    while idx + hold < len(dates):
        d0, d1 = dates[idx], dates[idx + hold]
        day = features[d0]
        day = day[
            (~day["is_st"]) & (~day["suspended"]) & (~day["is_limit_up"])
            & (day["amount_ma20"] >= 1e8) & (day["ret_20d"] < 0)
            & (day["listed_days"].fillna(999) >= 180)
        ].copy()
        if len(day) >= top_n:
            day["rank_amount"] = day["amount_ma20"].rank(method="first")
            day["rank_ret"] = day["ret_20d"].rank(method="first")
            day["score"] = day["rank_amount"] + day["rank_ret"]
            picks = day.nsmallest(top_n, "score")["ts_code"].tolist()
            r = []
            for code in picks:
                try:
                    p0 = float(close.at[d0, code]); p1 = float(close.at[d1, code])
                except Exception:
                    continue
                if p0 > 0 and np.isfinite(p1):
                    r.append(p1 / p0 - 1)
            if r:
                gross = float(np.mean(r))
                net = gross - cost_pct / 100
                period_returns.append(net)
                picks_log.append({"date": d0, "exit": d1, "n": len(r), "net": round(net * 100, 3)})
        # benchmark: equal-weight all eligible or index; use median stock return as proxy
        try:
            idx_ret = float(close.loc[d1].median() / close.loc[d0].median() - 1)
        except Exception:
            idx_ret = 0.0
        benchmark.append(idx_ret)
        idx += hold
    metrics = compute_trade_metrics([x * 100 for x in period_returns], weight=1.0)
    bench_total = float(np.prod([1 + x for x in benchmark]) - 1) if benchmark else 0.0
    return {
        "top_n": top_n, "hold": hold, "cost_pct": cost_pct,
        "periods": len(period_returns),
        "metrics": metrics,
        "benchmark_pct": round(bench_total * 100, 2),
        "excess_pct": round((metrics["equal_weight_compound_pct"] / 100 - bench_total) * 100, 2),
        "picks_tail": picks_log[-5:],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="20220101")
    parser.add_argument("--end", default="20251231")
    parser.add_argument("--top-n", type=int, default=20)
    parser.add_argument("--hold", type=int, default=5)
    parser.add_argument("--cost", type=float, default=0.2)
    args = parser.parse_args()
    wh = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
    try:
        panel = load_panel_from_warehouse(wh, args.start, args.end)
    finally:
        wh.close()
    result = run(panel, args.top_n, args.hold, args.cost)
    out = {
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "start": args.start, "end": args.end, **result,
    }
    path = _PROJECT_ROOT / "data" / "reports" / f"reversal_portfolio_{args.start}_{args.end}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"WROTE {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
