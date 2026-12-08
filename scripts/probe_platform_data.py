#!/usr/bin/env python3
"""多策略平台所需数据的能力探针（只读，不写交易）。

对当前 Tushare token 逐项调用，输出 available / no_permission / error。
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import tushare as ts

from dss.config import Config

TRADE_DATE = "20261125"
HIST_DATE = "20230104"


def main() -> int:
    pro = ts.pro_api(Config.TUSHARE_TOKEN)
    checks = []

    def realtime_sample():
        basic = pro.stock_basic(list_status="L", fields="ts_code")
        codes = [str(c).split(".")[0] for c in basic["ts_code"].tolist()][:500]
        return ts.get_realtime_quotes(codes)

    calls = [
        ("stock_basic_active", lambda: pro.stock_basic(list_status="L", fields="ts_code,name,industry,list_date")),
        ("stock_basic_delisted", lambda: pro.stock_basic(list_status="D", fields="ts_code,name,list_date,delist_date")),
        ("trade_cal", lambda: pro.trade_cal(exchange="SSE", start_date="20260101", end_date=TRADE_DATE)),
        ("daily_hist_full_market", lambda: pro.daily(trade_date=HIST_DATE)),
        ("daily_recent_full_market", lambda: pro.daily(trade_date=TRADE_DATE)),
        ("adj_factor", lambda: pro.adj_factor(ts_code="000001.SZ", start_date="20260101", end_date=TRADE_DATE)),
        ("daily_basic", lambda: pro.daily_basic(trade_date=TRADE_DATE, fields="ts_code,total_mv,circ_mv,turnover_rate,volume_ratio")),
        ("suspend_d", lambda: pro.suspend_d(trade_date=TRADE_DATE)),
        ("limit_list_d", lambda: pro.limit_list_d(trade_date=TRADE_DATE, limit_type="U")),
        ("stock_st", lambda: pro.stock_st(trade_date=TRADE_DATE)),
        ("income_vip", lambda: pro.income_vip(period="20250930")),
        ("fina_indicator_vip", lambda: pro.fina_indicator_vip(period="20250930")),
        ("realtime_quotes_500", realtime_sample),
        ("namechange", lambda: pro.namechange(ts_code="000001.SZ", start_date="20200101", end_date=TRADE_DATE)),
        ("disclosure_date", lambda: pro.disclosure_date(ts_code="000001.SZ", end_date=TRADE_DATE)),
        ("share_float", lambda: pro.share_float(ts_code="000001.SZ", start_date="20260101", end_date=TRADE_DATE)),
        ("dividend", lambda: pro.dividend(ts_code="000001.SZ")),
        ("moneyflow", lambda: pro.moneyflow(ts_code="000001.SZ", trade_date=TRADE_DATE)),
        ("index_daily", lambda: pro.index_daily(ts_code="000001.SH", start_date="20260101", end_date=TRADE_DATE)),
        ("stk_mins_1m_one_stock", lambda: pro.stk_mins(ts_code="000001.SZ", freq="1min", start_date=f"{TRADE_DATE[:4]}-{TRADE_DATE[4:6]}-{TRADE_DATE[6:]} 09:30:00", end_date=f"{TRADE_DATE[:4]}-{TRADE_DATE[4:6]}-{TRADE_DATE[6:]} 10:00:00")),
        ("ths_hot", lambda: pro.ths_hot(trade_date=TRADE_DATE)),
    ]

    for name, fn in calls:
        started = time.perf_counter()
        try:
            df = fn()
            elapsed = round(time.perf_counter() - started, 3)
            rows = int(len(df)) if df is not None else 0
            cols = list(df.columns)[:12] if df is not None and hasattr(df, "columns") else []
            checks.append({
                "capability": name,
                "status": "available" if rows > 0 else "empty",
                "rows": rows,
                "columns": cols,
                "elapsed_s": elapsed,
                "error": "",
            })
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time.perf_counter() - started, 3)
            msg = str(exc)
            status = "no_permission" if ("权限" in msg or "40203" in msg or "积分" in msg) else "error"
            checks.append({
                "capability": name,
                "status": status,
                "rows": 0,
                "columns": [],
                "elapsed_s": elapsed,
                "error": msg[:300],
            })

    summary = {
        "available": sum(1 for c in checks if c["status"] == "available"),
        "empty": sum(1 for c in checks if c["status"] == "empty"),
        "no_permission": sum(1 for c in checks if c["status"] == "no_permission"),
        "error": sum(1 for c in checks if c["status"] == "error"),
        "degraded": [
            c["capability"] for c in checks if c["status"] in ("empty", "no_permission", "error")
        ],
    }
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "trade_date": TRADE_DATE,
        "hist_date": HIST_DATE,
        "summary": summary,
        "checks": checks,
    }
    out_dir = _PROJECT_ROOT / "data" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "tushare_platform_probe.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"WROTE {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
