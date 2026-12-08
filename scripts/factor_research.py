#!/usr/bin/env python3
"""横截面因子研究：分位数前瞻收益/IC，用于寻找可用 edge（只读本地仓）。"""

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

FEATURES = [
    "pct_chg", "ret_5d", "ret_20d", "rsi6", "rsi2", "bias20",
    "vol_ratio", "close_pos", "atr_pct", "ma_ratio", "total_mv", "amount_ma20",
]


def prep(panel: pd.DataFrame, horizon: int) -> pd.DataFrame:
    df = panel.copy()
    df = df.sort_values(["ts_code", "trade_date"])
    g = df.groupby("ts_code", sort=False)
    df["fwd"] = g["close"].shift(-horizon) / df["close"] - 1
    df["atr_pct"] = df["atr14"] / df["close"]
    df["ma_ratio"] = df["ma20"] / df["ma60"] - 1
    df = df[df["fwd"].notna()]
    df = df[
        (~df["is_st"]) & (~df["suspended"]) & (~df["is_limit_up"])
        & (df["amount_ma20"] >= 1e8) & (df["listed_days"].fillna(999) >= 180)
    ]
    return df


def study(df: pd.DataFrame, horizon: int) -> dict:
    out = {}
    for feature in FEATURES:
        if feature not in df.columns:
            continue
        rows = []
        for date, day in df.groupby("trade_date"):
            day = day[[feature, "fwd"]].dropna()
            if len(day) < 100:
                continue
            try:
                day["q"] = pd.qcut(day[feature].rank(method="first"), 10, labels=False)
            except ValueError:
                continue
            means = day.groupby("q")["fwd"].mean()
            ic = day[feature].rank().corr(day["fwd"].rank())
            rows.append({
                "date": date, "ic": ic,
                **{f"q{int(q)}": float(v) for q, v in means.items()},
            })
        if not rows:
            continue
        frame = pd.DataFrame(rows)
        out[feature] = {
            "ic_mean": round(float(frame["ic"].mean()), 4),
            "ic_pos_rate": round(float((frame["ic"] > 0).mean()), 3),
            "q0_mean_pct": round(float(frame["q0"].mean() * 100), 4),
            "q9_mean_pct": round(float(frame["q9"].mean() * 100), 4),
            "long_q9_net_pct": round(float(frame["q9"].mean() * 100 - 0.2), 4),
            "long_q0_net_pct": round(float(frame["q0"].mean() * 100 - 0.2), 4),
            "days": len(frame),
        }
    return {"horizon": horizon, "features": out}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="20220101")
    parser.add_argument("--end", default="20241231")
    parser.add_argument("--horizons", default="1,3,5,10")
    args = parser.parse_args()
    wh = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
    try:
        panel = load_panel_from_warehouse(wh, args.start, args.end)
    finally:
        wh.close()
    panel = prep(panel, 1)  # filter once; fwd recomputed per horizon
    report = {
        "start": args.start, "end": args.end,
        "rows": len(panel),
        "horizons": {},
    }
    for horizon in [int(x) for x in args.horizons.split(",")]:
        df = panel.copy()
        g = df.groupby("ts_code", sort=False)
        df["fwd"] = g["close"].shift(-horizon) / df["close"] - 1
        df = df[df["fwd"].notna()]
        report["horizons"][str(horizon)] = study(df, horizon)
    out_dir = _PROJECT_ROOT / "data" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"factor_research_{args.start}_{args.end}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"WROTE {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
