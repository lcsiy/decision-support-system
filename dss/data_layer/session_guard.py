"""交易时段与交易日守卫。"""

from __future__ import annotations

from datetime import datetime, time
from typing import Optional, Tuple

from dss.data_layer.trading_calendar import TradeCalendar, normalize_date


class SessionError(ValueError):
    pass


MORNING_OPEN = time(9, 25)
MORNING_CLOSE = time(11, 31)
AFTERNOON_OPEN = time(13, 0)
AFTERNOON_CLOSE = time(15, 1)


def is_trading_session(dt: datetime, calendar: Optional[TradeCalendar] = None) -> Tuple[bool, str]:
    if dt.weekday() >= 5:
        return False, "周末"
    if calendar is not None and not calendar.is_open(normalize_date(dt)):
        return False, "非交易日/节假日"
    current = dt.time()
    if MORNING_OPEN <= current <= MORNING_CLOSE:
        return True, ""
    if AFTERNOON_OPEN <= current <= AFTERNOON_CLOSE:
        return True, ""
    return False, "非交易时段"


def require_trading_session(dt: datetime, calendar: Optional[TradeCalendar] = None) -> None:
    ok, reason = is_trading_session(dt, calendar)
    if not ok:
        raise SessionError(f"{dt.isoformat()} 不可交易: {reason}")
