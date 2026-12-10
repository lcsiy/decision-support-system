"""交易日历与行情日期校验。

所有“持仓几天”“今天能不能交易”“行情是否过期”的判断都必须走这里，
不再用自然日、星期几或日志条数。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, Optional

from dss.data_layer.tushare_vendor import get_tushare_trade_cal


class CalendarError(ValueError):
    """交易日历不可用或日期非法。"""


def normalize_date(value) -> str:
    """把 2026-01-02 / 20260102 / date / datetime 统一成 YYYYMMDD。"""
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    if len(digits) < 8:
        raise CalendarError(f"无法解析日期: {value!r}")
    return digits[:8]


def _to_date(ymd: str) -> date:
    return datetime.strptime(ymd, "%Y%m%d").date()


@dataclass(frozen=True)
class TradeCalendar:
    """``days`` 为 {YYYYMMDD: is_open}。未知日期按休市处理（fail-closed）。"""

    days: Dict[str, bool]

    def __post_init__(self):
        if not self.days:
            raise CalendarError("交易日历为空")

    def is_open(self, value) -> bool:
        return bool(self.days.get(normalize_date(value), False))

    def next_open(self, value, max_lookahead: int = 30) -> str:
        current = _to_date(normalize_date(value))
        for offset in range(1, max_lookahead + 1):
            candidate = current + timedelta(days=offset)
            key = candidate.strftime("%Y%m%d")
            if self.days.get(key):
                return key
        raise CalendarError(f"{value} 之后 {max_lookahead} 天内没有交易日")

    def prev_open(self, value, max_lookback: int = 30) -> str:
        current = _to_date(normalize_date(value))
        for offset in range(1, max_lookback + 1):
            candidate = current - timedelta(days=offset)
            key = candidate.strftime("%Y%m%d")
            if self.days.get(key):
                return key
        raise CalendarError(f"{value} 之前 {max_lookback} 天内没有交易日")

    def trading_days_held(self, entry_date, current_date, include_current: bool = True) -> int:
        """(entry, current] 之间的开市天数；entry==current 返回 0。

        include_current=False 时不计卖出/当前日，用于“不含退出日”的口径。
        """
        entry = _to_date(normalize_date(entry_date))
        current = _to_date(normalize_date(current_date))
        if current < entry:
            raise CalendarError(f"current {current_date} 早于 entry {entry_date}")
        end = current if include_current else current - timedelta(days=1)
        count = 0
        cursor = entry + timedelta(days=1)
        while cursor <= end:
            if self.days.get(cursor.strftime("%Y%m%d"), False):
                count += 1
            cursor += timedelta(days=1)
        return count

    def validate_quote_date(self, quote_date, trade_date) -> bool:
        """行情日期必须等于交易日；否则视为 stale。"""
        return normalize_date(quote_date) == normalize_date(trade_date)


def load_calendar(start_date, end_date, exchange: str = "SSE") -> TradeCalendar:
    raw = get_tushare_trade_cal(exchange, normalize_date(start_date), normalize_date(end_date))
    if not raw:
        raise CalendarError("无法获取交易日历")
    days = {normalize_date(k): bool(v) for k, v in raw.items()}
    return TradeCalendar(days=days)
