from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ClockPort(Protocol):
    def now_iso(self) -> str:
        ...

    def today(self) -> str:
        ...
