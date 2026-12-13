"""从本地仓库准备回测面板与每日 regime 状态。"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

import pandas as pd

from dss.analysis_engine.features import compute_feature_panel
from dss.application.regime_service import build_regime_snapshot
from dss.data_layer.data_status import DataUnavailable


def _read_optional(warehouse: Any, table: str, where: str = "", params=()) -> Optional[pd.DataFrame]:
    try:
        df = warehouse.read_df(table, where or None, params)
        return df if not df.empty else None
    except Exception:
        return None


def ensure_reference_data(
    warehouse: Any,
    client: Any,
    *,
    start_date: str,
    end_date: str,
    index_codes: Sequence[str] = ("000001.SH", "000300.SH"),
) -> None:
    """补齐 stock_basic 与指数日线到本地仓（幂等）。"""
    for status in ("L", "D"):
        df = client.stock_basic(list_status=status)
        if df is not None and not df.empty:
            warehouse.upsert_df("stock_basic", df, ("ts_code",))
    for code in index_codes:
        df = client.index_daily(code, start_date, end_date)
        if df is not None and not df.empty:
            warehouse.upsert_df("index_daily", df, ("trade_date", "ts_code"))


def load_panel_from_warehouse(
    warehouse: Any,
    start_date: str,
    end_date: str,
    lookback_days: int = 400,
) -> pd.DataFrame:
    start_ts = pd.Timestamp(str(start_date)) - pd.Timedelta(days=int(lookback_days))
    hist_start = start_ts.strftime("%Y%m%d")
    daily = warehouse.read_daily(start_date=hist_start, end_date=end_date)
    if daily.empty:
        raise DataUnavailable("daily", "warehouse daily empty for backtest range")
    from dss.strategies.common import is_main_board

    daily = daily[daily["ts_code"].astype(str).map(is_main_board)].reset_index(drop=True)
    basic = _read_optional(
        warehouse, "daily_basic", "trade_date >= ? AND trade_date <= ?",
        (hist_start, str(end_date)),
    )
    stock_st = _read_optional(
        warehouse, "stock_st", "trade_date >= ? AND trade_date <= ?",
        (hist_start, str(end_date)),
    )
    suspend = _read_optional(
        warehouse, "suspend", "trade_date >= ? AND trade_date <= ?",
        (hist_start, str(end_date)),
    )
    stock_basic = _read_optional(warehouse, "stock_basic")
    panel = compute_feature_panel(
        daily,
        daily_basic_df=basic,
        stock_basic_df=stock_basic,
        stock_st_df=stock_st,
        suspend_df=suspend,
    )
    panel = panel[panel["trade_date"].astype(str) >= str(start_date)]
    return panel.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)


def build_regime_states(
    panel: pd.DataFrame,
    warehouse: Any,
    index_code: str = "000001.SH",
) -> Dict[str, Dict[str, Any]]:
    index_df = _read_optional(warehouse, "index_daily", "ts_code = ?", (index_code,))
    if index_df is None or index_df.empty:
        raise DataUnavailable("index_daily", f"warehouse index_daily empty for {index_code}")
    index_df = index_df.sort_values("trade_date")
    breadth = _read_optional(warehouse, "breadth")
    if breadth is None or breadth.empty:
        raise DataUnavailable("breadth", "warehouse breadth empty")
    breadth = breadth.sort_values("trade_date")
    limits = _read_optional(warehouse, "limit_list")
    benchmark = _read_optional(warehouse, "index_daily", "ts_code = ?", ("000300.SH",))
    benchmark = dict(zip(benchmark.trade_date, benchmark.close)) if benchmark is not None else {}

    states: Dict[str, Dict[str, Any]] = {}
    for date in sorted(panel["trade_date"].astype(str).unique()):
        idx = index_df[index_df["trade_date"].astype(str) <= date].tail(260)
        br = breadth[breadth["trade_date"].astype(str) <= date].tail(60)
        series = [float(x) for x in pd.to_numeric(br["up_ratio"], errors="coerce").dropna()]
        today_rows = breadth[breadth["trade_date"].astype(str) == date]
        today = float(today_rows["up_ratio"].iloc[-1]) if not today_rows.empty else None
        up = down = 0
        if limits is not None and "limit" in limits.columns:
            rows = limits[limits["trade_date"].astype(str) == date]
            up = int((rows["limit"].astype(str).str.upper() == "U").sum())
            down = int((rows["limit"].astype(str).str.upper() == "D").sum())
        try:
            snap = build_regime_snapshot(
                idx, series, today, as_of=date,
                limit_up_count=up, limit_down_count=down,
            )
            idx_close = pd.to_numeric(idx["close"], errors="coerce").dropna()
            index_ret_20d = (
                float((idx_close.iloc[-1] / idx_close.iloc[-21] - 1) * 100)
                if len(idx_close) >= 21 else 0.0
            )
            states[date] = {
                "strategic_score": snap.strategic_score,
                "tactical_score": snap.tactical_score,
                "regime": snap.base_regime,
                "breadth_today": snap.breadth_today,
                "breadth_thrust": snap.breadth_thrust,
                "data_complete": snap.data_complete,
                "index_ret_20d": index_ret_20d,
                "snapshot": snap,
                "benchmark_close": benchmark.get(date),
            }
        except DataUnavailable as exc:
            states[date] = {
                "strategic_score": 0.0, "tactical_score": 0.0,
                "regime": "crisis", "breadth_today": 0.0,
                "breadth_thrust": False, "data_complete": False,
                "error": str(exc),
            }
    return states
