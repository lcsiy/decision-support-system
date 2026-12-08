#!/usr/bin/env python3
"""核对某交易日的真实盘面与 regime 判定（只读）。

用法:
  python scripts/verify_market_day.py --date 20261127 --etf 588000.SH
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.analysis_engine.market_regime import MarketRegimeClassifier, RegimeInputs, breadth_from_daily
from dss.config import Config
from dss.data_layer.tushare_client import TushareClient
from dss.data_layer.tushare_vendor import get_tushare_index_daily


def full_market_breadth(client: TushareClient, trade_date: str):
    df = client.daily(trade_date=trade_date)
    if df is None or df.empty:
        return None
    values = pd.to_numeric(df.get("pct_chg"), errors="coerce").dropna()
    if values.empty:
        return None
    return {
        "trade_date": trade_date,
        "count": int(len(values)),
        "up_ratio": round(float((values > 0).mean()), 4),
        "median_pct": round(float(values.median()), 3),
        "up_count": int((values > 0).sum()),
        "down_count": int((values < 0).sum()),
    }


def fund_daily(ts_code: str, start_date: str, end_date: str):
    import tushare as ts

    pro = ts.pro_api(Config.TUSHARE_TOKEN)
    for fn in ("fund_daily", "daily"):
        try:
            df = getattr(pro, fn)(ts_code=ts_code, start_date=start_date, end_date=end_date)
            if df is not None and not df.empty:
                return df.sort_values("trade_date").reset_index(drop=True)
        except Exception:
            continue
    return pd.DataFrame()


def main() -> int:
    parser = argparse.ArgumentParser(description="核对交易日真实盘面")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--etf", default="588000.SH")
    parser.add_argument("--start", default="20260601")
    args = parser.parse_args()

    client = TushareClient(Config)
    idx = client.index_daily(ts_code="000001.SH", start_date=args.start, end_date=args.date)
    if idx is None or idx.empty:
        print("无法获取指数日线")
        return 1
    idx = idx.sort_values("trade_date").reset_index(drop=True)
    close = pd.to_numeric(idx["close"], errors="coerce")
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    last = idx.iloc[-1]
    prev = idx.iloc[-2] if len(idx) >= 2 else last
    slope = (ma20.iloc[-1] / ma20.iloc[-6] - 1) * 100 if len(ma20) >= 6 else None
    vol_series = pd.to_numeric(idx.get("pct_chg"), errors="coerce") if "pct_chg" in idx.columns else close.pct_change() * 100
    volatility = float(vol_series.tail(20).std()) if vol_series.notna().sum() >= 10 else None
    change = (float(last["close"]) / float(prev["close"]) - 1) * 100 if float(prev["close"]) else None

    prev_date = str(prev["trade_date"])
    today_breadth = full_market_breadth(client, args.date)
    prev_breadth = full_market_breadth(client, prev_date)

    classifier = MarketRegimeClassifier()
    base = dict(
        index_close=float(last["close"]),
        ma20=float(ma20.iloc[-1]) if pd.notna(ma20.iloc[-1]) else None,
        ma60=float(ma60.iloc[-1]) if pd.notna(ma60.iloc[-1]) else None,
        ma20_slope_pct=float(slope) if slope is not None else None,
        volatility_pct=volatility,
        index_change_pct=change,
    )
    regime_today = classifier.classify(RegimeInputs(
        **base, breadth_up_ratio=(today_breadth or {}).get("up_ratio"),
    ))
    regime_prev = classifier.classify(RegimeInputs(
        **base, breadth_up_ratio=(prev_breadth or {}).get("up_ratio"),
    ))

    etf = fund_daily(args.etf, args.start, args.date)
    etf_ret = None
    if not etf.empty and len(etf) >= 2:
        etf_ret = {
            "ts_code": args.etf,
            "prev_date": str(etf.iloc[-2]["trade_date"]),
            "prev_close": float(etf.iloc[-2]["close"]),
            "date": str(etf.iloc[-1]["trade_date"]),
            "close": float(etf.iloc[-1]["close"]),
            "return_pct": round((float(etf.iloc[-1]["close"]) / float(etf.iloc[-2]["close"]) - 1) * 100, 2),
        }

    star = get_tushare_index_daily("000688.SH", args.start, args.date)
    star_ret = None
    if star is not None and not star.empty and len(star) >= 2:
        star = star.sort_values("trade_date").reset_index(drop=True)
        star_ret = {
            "ts_code": "000688.SH",
            "prev_date": str(star.iloc[-2]["trade_date"]),
            "prev_close": float(star.iloc[-2]["close"]),
            "date": str(star.iloc[-1]["trade_date"]),
            "close": float(star.iloc[-1]["close"]),
            "return_pct": round((float(star.iloc[-1]["close"]) / float(star.iloc[-2]["close"]) - 1) * 100, 2),
        }

    result = {
        "date": args.date,
        "index": {
            "prev_date": prev_date,
            "prev_close": float(prev["close"]),
            "close": float(last["close"]),
            "change_pct": round(change, 2) if change is not None else None,
            "ma20": round(float(ma20.iloc[-1]), 2) if pd.notna(ma20.iloc[-1]) else None,
            "ma60": round(float(ma60.iloc[-1]), 2) if pd.notna(ma60.iloc[-1]) else None,
            "ma20_slope_pct": round(float(slope), 3) if slope is not None else None,
            "volatility_pct": round(volatility, 3) if volatility is not None else None,
        },
        "breadth_prev": prev_breadth,
        "breadth_today": today_breadth,
        "regime_with_prev_breadth": regime_prev.to_dict(),
        "regime_with_today_breadth": regime_today.to_dict(),
        "etf": etf_ret,
        "star_index": star_ret,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
