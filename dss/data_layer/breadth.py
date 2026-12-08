"""市场宽度与 breadth thrust 计算。"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

import pandas as pd

from dss.data_layer.data_status import DataStatus, DataUnavailable


def breadth_from_daily(df: pd.DataFrame) -> Optional[float]:
    """全市场日线 → 上涨家数占比；数据不足返回 None。"""
    if df is None or df.empty or "pct_chg" not in df.columns:
        return None
    values = pd.to_numeric(df["pct_chg"], errors="coerce").dropna()
    if len(values) < 100:
        return None
    return float((values > 0).mean())


def breadth_from_quotes(quotes: dict, min_coverage: int = 1000) -> Optional[float]:
    """全市场实时报价 → 当日上涨家数占比；覆盖不足返回 None。"""
    if not quotes:
        return None
    up = total = 0
    for q in quotes.values():
        if not isinstance(q, dict):
            continue
        price = q.get("price", q.get("current", q.get("close", q.get("last"))))
        pre_close = q.get("pre_close", q.get("preclose", q.get("yesterday_close")))
        try:
            p, pc = float(price), float(pre_close)
        except (TypeError, ValueError):
            continue
        if p <= 0 or pc <= 0:
            continue
        total += 1
        if p > pc:
            up += 1
    if total < min_coverage:
        return None
    return up / total


def breadth_status(
    ratio: Optional[float],
    *,
    as_of: str,
    source: str,
    coverage: int,
    dataset: str = "realtime_breadth",
) -> DataStatus:
    if ratio is None or coverage <= 0:
        raise DataUnavailable(dataset, "breadth coverage/ratio unavailable")
    return DataStatus(
        dataset=dataset,
        as_of=as_of,
        source=source,
        is_stale=False,
        coverage=coverage,
        data_gap=None,
        fallback_allowed=False,
    )


def ema(values: Sequence[float], span: int = 10) -> pd.Series:
    return pd.Series(values, dtype="float64").ewm(span=span, adjust=False).mean()


def is_breadth_thrust(
    breadth_series: Iterable[float],
    low: float = 0.40,
    high: float = 0.615,
    span: int = 10,
    lookback: int = 30,
) -> bool:
    """Zweig breadth thrust：10 日 EMA 从 <0.40 升到 >0.615。"""
    series = [float(x) for x in breadth_series]
    if len(series) < span + 2:
        return False
    ema_series = ema(series, span=span)
    recent = ema_series.tail(lookback)
    crossed_low = bool((recent < low).any())
    return crossed_low and float(recent.iloc[-1]) > high
