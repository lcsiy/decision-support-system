#!/usr/bin/env python3
"""用历史 legacy 每日快照 vs 新策略做 shadow 对照（不产生订单）。"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.analysis_engine.features import row_to_features
from dss.application.shadow import compare_day, write_report
from dss.backtest.prepare import build_regime_states, load_panel_from_warehouse
from dss.config import Config
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import MarketSnapshot, Position, SignalAction, StrategyReview
from dss.strategies.momentum_v2 import MomentumDailyV2
from dss.strategies.trend_pullback_v2 import TrendPullbackV2


def load_legacy(start: str, end: str):
    rows = {}
    for path in sorted(glob.glob(str(_PROJECT_ROOT / "data" / "swing" / "daily" / "*_swing.json"))):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        date = str(data.get("date") or "")
        if start <= date <= end:
            rows[date] = data
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="legacy vs 平台 shadow")
    parser.add_argument("--start", default="20260723")
    parser.add_argument("--end", default="20261126")
    args = parser.parse_args()

    legacy = load_legacy(args.start, args.end)
    if not legacy:
        print("没有 legacy 每日快照")
        return 2
    dates = sorted(legacy)
    warehouse = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
    try:
        panel = load_panel_from_warehouse(warehouse, dates[0], dates[-1])
        states = build_regime_states(panel, warehouse)
    finally:
        warehouse.close()

    by_date = {str(d): g for d, g in panel.groupby("trade_date", sort=True)}
    strategies = [MomentumDailyV2(), TrendPullbackV2()]
    legacy_positions = {}
    days = []

    for date in dates:
        day_df = by_date.get(date)
        if day_df is None:
            continue
        features = {str(r["ts_code"]): row_to_features(r) for _, r in day_df.iterrows()}
        state = states.get(date, {"data_complete": False, "strategic_score": 0, "regime": "crisis"})
        snap = MarketSnapshot(
            as_of=date, trade_date=date, source="shadow", adjustment="none",
            is_intraday=False, features=features, index_state=state,
        )
        legacy_day = legacy[date]

        platform_signals = []
        seen = set()
        for strategy in strategies:
            for signal in strategy.generate_signals(snap, {"positions": [], "equity": 0}) or []:
                if signal.action == SignalAction.BUY and signal.ts_code not in seen:
                    platform_signals.append(signal)
                    seen.add(signal.ts_code)
        # 与 legacy 池容量对齐：最多 3 个空位，按信号强度取前 N
        slots = max(0, 3 - len(legacy_positions))
        platform_signals = sorted(
            platform_signals,
            key=lambda s: (-s.confidence, s.strategy_id, s.ts_code),
        )[:slots]

        platform_reviews = []
        for position in legacy_positions.values():
            for strategy in strategies:
                review = strategy.review_position(position, snap)
                if review.action == SignalAction.SELL:
                    platform_reviews.append(review)
                    break

        days.append(compare_day(date, legacy_day, platform_signals, platform_reviews))

        # 更新 legacy 虚拟仓位：先卖后买
        for sell in (legacy_day.get("pool_review") or {}).get("sell_decisions", []) or []:
            legacy_positions.pop(str(sell.get("ts_code")), None)
        for pick in legacy_day.get("new_picks", []) or []:
            code = str(pick.get("ts_code") or "")
            entry = float(pick.get("entry_price") or pick.get("buy_price") or 0)
            if not code or entry <= 0 or code in legacy_positions:
                continue
            legacy_positions[code] = Position(
                position_id=code, strategy_id="swing-legacy", sleeve_id="swing-legacy",
                ts_code=code, qty=100, entry_price=entry, entry_date=date,
                stop_price=round(entry * 0.95, 2),
            )

    out = _PROJECT_ROOT / "data" / "reports" / "shadow_legacy_vs_platform_2026.md"
    write_report(days, out)
    print(f"days={len(days)}")
    print(f"WROTE {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
