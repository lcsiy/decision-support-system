"""系统时钟与交易日历适配器。"""

from __future__ import annotations

from datetime import datetime

from dss.data_layer.trading_calendar import TradeCalendar


class SystemClock:
    def now_iso(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    def today(self) -> str:
        return datetime.now().strftime("%Y%m%d")


class TradeCalendarAdapter:
    def __init__(self, calendar: TradeCalendar):
        self.calendar = calendar

    def is_open(self, trade_date: str) -> bool:
        return self.calendar.is_open(trade_date)

    def prev_open(self, trade_date: str) -> str:
        return self.calendar.prev_open(trade_date)

    def next_open(self, trade_date: str) -> str:
        return self.calendar.next_open(trade_date)
