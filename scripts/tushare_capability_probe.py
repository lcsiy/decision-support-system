#!/usr/bin/env python3
"""Tushare 数据能力探针（只读）。

验证：股票列表、交易日历、全市场日线、复权因子、实时行情、分钟接口。
输出 data/reports/tushare_capability_report.{json,md}。
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.config import Config
from dss.data_layer.tushare_client import TushareClient
from dss.data_layer.tushare_vendor import (
    get_tushare_adj_factor,
    get_tushare_daily_df,
    get_tushare_stock_basic,
    get_tushare_trade_cal,
)

REPORT_DIR = _PROJECT_ROOT / "data" / "reports"


def timed(fn, *args, **kwargs):
    started = time.perf_counter()
    error = None
    result = None
    try:
        result = fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 探针需要记录所有失败
        error = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
    elapsed = round(time.perf_counter() - started, 3)
    return result, error, elapsed


def main() -> int:
    Config.validate()
    checks = []

    # 1. 股票列表
    basic, err, elapsed = timed(get_tushare_stock_basic)
    basic_ok = basic is not None and not getattr(basic, "empty", True)
    checks.append({
        "capability": "stock_basic",
        "ok": basic_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "rows": int(len(basic)) if basic_ok else 0,
            "first_rows": basic.head(3).to_dict("records") if basic_ok else [],
            "order_note": "若首行是最新上市日期则为按 list_date 倒序，选股不能依赖接口顺序",
        },
    })

    # 2. 交易日历（含国庆）
    cal, err, elapsed = timed(get_tushare_trade_cal, "SSE", "20260925", "20261012")
    cal_ok = bool(cal)
    checks.append({
        "capability": "trade_cal",
        "ok": cal_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "days": len(cal or {}),
            "national_day": {d: cal.get(d) for d in ("20261001", "20261002", "20261005", "20261008")} if cal else {},
        },
    })

    # 3. 全市场日线
    daily, err, elapsed = timed(get_tushare_daily_df, "000001.SZ", "20261101", "20261125", True, (5, 10, 20, 60))
    daily_ok = daily is not None and not getattr(daily, "empty", True)
    checks.append({
        "capability": "daily",
        "ok": daily_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "rows": int(len(daily)) if daily_ok else 0,
            "columns": list(daily.columns) if daily_ok else [],
            "last_trade_date": str(daily["trade_date"].iloc[-1]) if daily_ok else None,
            "has_ma60": bool(daily_ok and "ma60" in daily.columns and daily["ma60"].notna().any()),
        },
    })

    # 4. 复权因子
    adj, err, elapsed = timed(get_tushare_adj_factor, "000001.SZ", "20260101", "20261125")
    adj_ok = adj is not None and not getattr(adj, "empty", True)
    checks.append({
        "capability": "adj_factor",
        "ok": adj_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "rows": int(len(adj)) if adj_ok else 0,
            "columns": list(adj.columns) if adj_ok else [],
            "last": adj.tail(1).to_dict("records") if adj_ok else [],
        },
    })

    # 5. 实时行情
    client = TushareClient(Config)
    rt, err, elapsed = timed(client.get_realtime_quotes, ["000001", "600519", "301660"])
    rt_ok = rt is not None and not getattr(rt, "empty", True)
    checks.append({
        "capability": "realtime_quote",
        "ok": rt_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "rows": int(len(rt)) if rt_ok else 0,
            "columns": list(rt.columns) if rt_ok else [],
            "sample": rt.head(3).to_dict("records") if rt_ok else [],
        },
    })

    # 6. 分钟接口（stk_mins，需高积分；失败则记录降级）
    try:
        import tushare as ts

        pro = ts.pro_api(Config.TUSHARE_TOKEN)
        mins, err, elapsed = timed(
            pro.stk_mins,
            ts_code="000001.SZ",
            freq="1min",
            start_date="2026-11-25 09:30:00",
            end_date="2026-11-25 10:00:00",
        )
        mins_ok = mins is not None and not getattr(mins, "empty", True)
    except Exception as exc:  # noqa: BLE001
        mins, err, elapsed, mins_ok = None, f"{type(exc).__name__}: {exc}", 0.0, False
    checks.append({
        "capability": "stk_mins",
        "ok": mins_ok,
        "elapsed_s": elapsed,
        "error": err,
        "detail": {
            "rows": int(len(mins)) if mins_ok else 0,
            "columns": list(mins.columns) if mins_ok else [],
            "fallback": "不可用则继续用 get_realtime_quotes 逐分钟采集，并在回测中只用日线",
        },
    })

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "checks": checks,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = REPORT_DIR / "tushare_capability_report.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

    lines = ["# Tushare 数据能力报告", "", f"- 生成时间：{report['generated_at']}", ""]
    lines += ["| 能力 | 通过 | 耗时(s) | 错误 | 关键信息 |", "|---|---:|---:|---|---|"]
    for c in checks:
        detail = c["detail"]
        lines.append(
            f"| {c['capability']} | {'✅' if c['ok'] else '❌'} | {c['elapsed_s']} | "
            f"{c['error'] or ''} | {json.dumps(detail, ensure_ascii=False)[:220]} |"
        )
    lines += [
        "",
        "## 结论",
        "",
        "- `stock_basic` 若按 list_date 倒序返回，选股必须先横截面排序，不能取前 100。",
        "- `adj_factor` 可用则日线统一前复权；不可用则暂停回测/实盘，不得用未复权价格。",
        "- 实时行情仅用于盘中快照与采集，必须校验行情日期；分钟接口不可用时降级为日线决策。",
    ]
    md_path = REPORT_DIR / "tushare_capability_report.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print(f"\nJSON: {json_path}")
    print(f"Markdown: {md_path}")
    return 0 if all(c["ok"] for c in checks if c["capability"] != "stk_mins") else 1


if __name__ == "__main__":
    raise SystemExit(main())
