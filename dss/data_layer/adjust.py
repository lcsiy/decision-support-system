"""复权处理：前复权（qfq）/后复权（hfq）。

Tushare ``pro.daily`` 返回不复权价格；除权除息会造成假跳空、假均线、假止损。
本模块用 ``adj_factor`` 统一复权口径，缺因子时 fail-closed（抛错，不静默）。
"""

from __future__ import annotations

from typing import Iterable, List, Sequence

import pandas as pd


class AdjustError(ValueError):
    """复权失败（缺因子、缺字段、数据不连续）。"""


PRICE_COLS = ("open", "high", "low", "close")


def _merge_factors(df: pd.DataFrame, factors: pd.DataFrame) -> pd.DataFrame:
    if factors is None or factors.empty:
        raise AdjustError("复权因子为空")
    if "trade_date" not in factors.columns or "adj_factor" not in factors.columns:
        raise AdjustError("复权因子缺少 trade_date/adj_factor 字段")

    right = factors[["trade_date", "adj_factor"]].copy()
    right["trade_date"] = right["trade_date"].astype(str)
    merged = df.copy()
    merged["trade_date"] = merged["trade_date"].astype(str)
    merged = merged.merge(right, on="trade_date", how="left", validate="one_to_one")
    if merged["adj_factor"].isna().any():
        missing = merged.loc[merged["adj_factor"].isna(), "trade_date"].head(5).tolist()
        raise AdjustError(f"以下交易日缺少复权因子: {missing}")
    return merged.sort_values("trade_date").reset_index(drop=True)


def apply_qfq(
    df: pd.DataFrame,
    factors: pd.DataFrame,
    price_cols: Sequence[str] = PRICE_COLS,
) -> pd.DataFrame:
    """前复权：以最后一个交易日的因子为基准，历史价格向前调整。"""
    merged = _merge_factors(df, factors)
    latest = float(merged["adj_factor"].iloc[-1])
    if latest <= 0:
        raise AdjustError(f"最新复权因子无效: {latest}")
    merged["price_factor"] = merged["adj_factor"].astype(float) / latest
    for col in price_cols:
        if col not in merged.columns:
            continue
        raw = merged[col].astype(float)
        merged[f"{col}_raw"] = raw
        merged[col] = raw * merged["price_factor"]
    merged["adjustment"] = "qfq"
    return merged


def apply_hfq(
    df: pd.DataFrame,
    factors: pd.DataFrame,
    price_cols: Sequence[str] = PRICE_COLS,
) -> pd.DataFrame:
    """后复权：价格乘以累计因子。"""
    merged = _merge_factors(df, factors)
    merged["price_factor"] = merged["adj_factor"].astype(float)
    for col in price_cols:
        if col not in merged.columns:
            continue
        raw = merged[col].astype(float)
        merged[f"{col}_raw"] = raw
        merged[col] = raw * merged["price_factor"]
    merged["adjustment"] = "hfq"
    return merged


def check_price_continuity(
    df: pd.DataFrame,
    max_gap: float = 0.2,
    price_col: str = "close",
) -> List[dict]:
    """返回相邻交易日超过 max_gap 的跳变，用于发现未复权/坏数据。"""
    if df is None or df.empty or price_col not in df.columns:
        return []
    frame = df.sort_values("trade_date").reset_index(drop=True)
    issues: List[dict] = []
    for i in range(1, len(frame)):
        prev = float(frame[price_col].iloc[i - 1])
        cur = float(frame[price_col].iloc[i])
        if prev <= 0:
            continue
        gap = cur / prev - 1
        if abs(gap) > max_gap:
            issues.append({
                "prev_date": str(frame["trade_date"].iloc[i - 1]),
                "date": str(frame["trade_date"].iloc[i]),
                "prev": prev,
                "current": cur,
                "gap_pct": round(gap * 100, 2),
            })
    return issues
