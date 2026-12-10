from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CalendarPort(Protocol):
    def is_open(self, trade_date: str) -> bool:
        ...

    def prev_open(self, trade_date: str) -> str:
        ...

    def next_open(self, trade_date: str) -> str:
        ...
