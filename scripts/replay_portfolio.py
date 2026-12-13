"""连续区间、独立账本，用日常代码回放原策略清单，并提供仅观察熔断的诊断组。"""
import argparse
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.backtest.prepare import load_panel_from_warehouse, build_regime_states
from dss.backtest.replay import PanelFeed, Replay, replay_day
from dss.config import Config
from dss.data_layer.warehouse import Warehouse


def run(start, end, warmup, initial, dest, groups=None):
    groups = groups or {"fixed": Replay(), "observe": Replay(observe_pause=True)}
    for name in groups:
        (dest / name).mkdir(parents=True)
    # 按自然年分批构建面板，每批沿用同一账本和完整交易日历。
    for year in range(int(start[:4]), int(end[:4]) + 1):
        first, last = max(start, f"{year}0101"), min(end, f"{year}1231")
        _run_year(first, last, warmup, initial, dest, groups)


def _run_year(start, end, warmup, initial, dest, groups):
    wh = Warehouse.read_only(Config.DATA_DIR / "warehouse" / "market.db")
    try:
        adapter = PlatformMarketDataAdapter(wh, sync_missing=False)
        sectors = adapter.sector_map()
        panel = load_panel_from_warehouse(wh, start, end, lookback_days=warmup)
        states = build_regime_states(panel, wh)
        sessions = adapter.sessions(end)
        dates = [d for d in sessions if start <= d]
        if not dates or dates != sorted(states) or any(not v["data_complete"] for v in states.values()):
            raise ValueError("区间存在交易日或市场状态缺口")
        adapter.check_history(dates[0])
        returns = pd.read_sql_query(
            "SELECT trade_date,ts_code,pct_chg FROM daily WHERE trade_date BETWEEN ? AND ?",
            wh.conn, params=([d for d in sessions if d < start][-60], end),
        ).pivot(index="trade_date", columns="ts_code", values="pct_chg")
    finally:
        wh.close()
    feed = PanelFeed(panel, states, sectors, returns)
    feed.dates = sessions
    for n, date in enumerate(feed):
        for name, options in groups.items():
            r = replay_day(feed, dest / name, initial, options)
            errors = [f for f in r["failures"] if f.get("stage") not in ("allocation", "sell_tradability", "risk")]
            if errors:
                raise RuntimeError(errors)
            if n % 30 == 0 or date == dates[-1]:
                print(date, name, r["account"]["equity"], r["risk_pause"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--initial", type=float, default=Config.ACCOUNT_EQUITY)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    dest = args.out or Path(tempfile.mkdtemp(prefix="dss-replay-"))
    print(dest, flush=True)
    for first, last, days in (("20260901", "20261204", 92), ("20250101", "20251231", 120)):
        run(first, last, days, args.initial, dest / first)
