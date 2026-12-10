"""统一的行情快照（MarketSnapshot）。

解决“评分用 T-1 日线、成交用实时价”的时点错位：
- 历史日线按原样进入 bars，source='daily'。
- 盘中传入实时报价时，合成“截至 as_of 的今日 bar”，source='realtime'，
  is_synthetic=True；如果日线里已有今天，则替换而不是重复追加。
- 所有下游（评分、风控、LLM、执行、绩效）只读同一个快照。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd


class SnapshotError(ValueError):
    """快照构建失败（数据不满足一致性要求）。"""


@dataclass(frozen=True)
class PriceBar:
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    amount: float = 0.0
    pct_chg: float = 0.0
    source: str = "daily"          # daily / realtime / minute
    adjustment: str = "none"       # qfq / hfq / none
    as_of: str = ""                # 该 bar 的数据时点
    is_synthetic: bool = False     # 由实时价合成的今日 bar

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_date": self.trade_date,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "amount": self.amount,
            "pct_chg": self.pct_chg,
            "source": self.source,
            "adjustment": self.adjustment,
            "as_of": self.as_of,
            "is_synthetic": self.is_synthetic,
        }


@dataclass(frozen=True)
class MarketSnapshot:
    as_of: str
    trade_date: str
    source: str
    adjustment: str
    is_intraday: bool
    bars: Tuple[PriceBar, ...]
    index_state: Dict[str, Any] = field(default_factory=dict)
    breadth: Dict[str, Any] = field(default_factory=dict)

    @property
    def latest(self) -> PriceBar:
        if not self.bars:
            raise SnapshotError("快照为空")
        return self.bars[-1]

    @property
    def has_synthetic_today(self) -> bool:
        return bool(self.bars and self.bars[-1].is_synthetic and self.bars[-1].trade_date == self.trade_date)

    def history(self, include_synthetic: bool = False) -> Tuple[PriceBar, ...]:
        if include_synthetic:
            return self.bars
        return tuple(b for b in self.bars if not b.is_synthetic)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "as_of": self.as_of,
            "trade_date": self.trade_date,
            "source": self.source,
            "adjustment": self.adjustment,
            "is_intraday": self.is_intraday,
            "has_synthetic_today": self.has_synthetic_today,
            "bars": [b.to_dict() for b in self.bars],
            "index_state": self.index_state,
            "breadth": self.breadth,
        }


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or (isinstance(value, float) and value != value):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _quote_date(quote: Dict[str, Any]) -> str:
    for key in ("trade_date", "date", "datetime", "time"):
        value = quote.get(key)
        if value:
            text = str(value)
            digits = "".join(ch for ch in text[:10] if ch.isdigit())
            if len(digits) >= 8:
                return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _quote_price(quote: Dict[str, Any]) -> float:
    for key in ("price", "current", "close", "last", "trade", "最新价"):
        value = quote.get(key)
        if value is not None:
            price = _as_float(value)
            if price > 0:
                return price
    return 0.0


def _daily_bars(df: pd.DataFrame, adjustment: str, as_of: str) -> List[PriceBar]:
    required = {"trade_date", "open", "high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise SnapshotError(f"日线缺少字段: {sorted(missing)}")

    bars: List[PriceBar] = []
    seen = set()
    for _, row in df.iterrows():
        date = str(row["trade_date"])
        if date in seen:
            raise SnapshotError(f"日线存在重复交易日: {date}")
        seen.add(date)
        bars.append(PriceBar(
            trade_date=date,
            open=_as_float(row["open"]),
            high=_as_float(row["high"]),
            low=_as_float(row["low"]),
            close=_as_float(row["close"]),
            volume=_as_float(row.get("vol", row.get("volume", 0))),
            amount=_as_float(row.get("amount", 0)),
            pct_chg=_as_float(row.get("pct_chg", 0)),
            source="daily",
            adjustment=adjustment,
            as_of=as_of,
            is_synthetic=False,
        ))
    bars.sort(key=lambda b: b.trade_date)
    return bars


def build_snapshot(
    daily_df: pd.DataFrame,
    as_of: str,
    trade_date: str,
    realtime_quote: Optional[Dict[str, Any]] = None,
    adjustment: str = "none",
    is_intraday: bool = False,
    index_state: Optional[Dict[str, Any]] = None,
    breadth: Optional[Dict[str, Any]] = None,
) -> MarketSnapshot:
    """构建单一价格时点的快照。"""
    if daily_df is None:
        daily_df = pd.DataFrame()
    bars = _daily_bars(daily_df, adjustment, as_of) if not daily_df.empty else []

    if realtime_quote and is_intraday:
        quote_date = _quote_date(realtime_quote)
        if quote_date and quote_date != trade_date:
            raise SnapshotError(f"实时行情日期 {quote_date} 与交易日 {trade_date} 不一致")
        price = _quote_price(realtime_quote)
        if price <= 0:
            raise SnapshotError("实时行情缺少有效价格")

        pre_close = _as_float(realtime_quote.get("pre_close", 0))
        pct_chg = _as_float(realtime_quote.get("pct_chg", 0))
        if not pct_chg and pre_close > 0:
            pct_chg = (price / pre_close - 1) * 100

        today = PriceBar(
            trade_date=trade_date,
            open=_as_float(realtime_quote.get("open", price)),
            high=_as_float(realtime_quote.get("high", price)),
            low=_as_float(realtime_quote.get("low", price)),
            close=price,
            volume=_as_float(realtime_quote.get("volume", realtime_quote.get("vol", 0))),
            amount=_as_float(realtime_quote.get("amount", 0)),
            pct_chg=round(pct_chg, 4),
            source="realtime",
            adjustment=adjustment,
            as_of=as_of,
            is_synthetic=True,
        )
        if bars and bars[-1].trade_date == trade_date:
            bars[-1] = today
        elif bars and bars[-1].trade_date > trade_date:
            raise SnapshotError(f"日线最后一根 {bars[-1].trade_date} 晚于交易日 {trade_date}")
        else:
            bars.append(today)

    if not bars:
        raise SnapshotError("日线与实时行情均为空")

    return MarketSnapshot(
        as_of=as_of,
        trade_date=trade_date,
        source="realtime" if any(b.source == "realtime" for b in bars) else "daily",
        adjustment=adjustment,
        is_intraday=bool(is_intraday),
        bars=tuple(bars),
        index_state=index_state or {},
        breadth=breadth or {},
    )
