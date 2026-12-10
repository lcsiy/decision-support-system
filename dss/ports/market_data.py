from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, Sequence, Tuple, runtime_checkable

from dss.data_layer.data_status import DataStatus
from dss.domain.models import Bar, MarketSnapshot


@runtime_checkable
class MarketDataPort(Protocol):
    def snapshot(self, trade_date: str, as_of: str, codes: Optional[Sequence[str]] = None) -> MarketSnapshot:
        ...

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        ...

    def realtime_breadth(
        self,
        trade_date: str,
        codes: Optional[Sequence[str]] = None,
        min_coverage: int = 1000,
    ) -> Tuple[float, DataStatus]:
        ...

    def daily_history(self, ts_code: str, start_date: str, end_date: str) -> list[Bar]:
        ...
