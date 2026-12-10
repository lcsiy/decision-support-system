"""回测/历史研究用的只读行情适配器。

只读本地 SQLite 批量仓，不实例化 Tushare 客户端；实时方法 fail-closed。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from dss.data_layer.data_status import DataStatus, DataUnavailable
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import Bar, MarketSnapshot


class WarehouseMarketDataAdapter:
    def __init__(self, warehouse: Warehouse):
        self.warehouse = warehouse

    @staticmethod
    def _bars(df: pd.DataFrame, as_of: str) -> List[Bar]:
        bars: List[Bar] = []
        for _, row in df.iterrows():
            bars.append(Bar(
                trade_date=str(row.get("trade_date", "")),
                open=float(row.get("open", 0) or 0),
                high=float(row.get("high", 0) or 0),
                low=float(row.get("low", 0) or 0),
                close=float(row.get("close", 0) or 0),
                volume=float(row.get("vol", row.get("volume", 0)) or 0),
                amount=float(row.get("amount", 0) or 0),
                pct_chg=float(row.get("pct_chg", 0) or 0),
                source="warehouse",
                adjustment="none",
                as_of=as_of,
                ts_code=str(row.get("ts_code", "")),
            ))
        return bars

    def snapshot(
        self,
        trade_date: str,
        as_of: str,
        codes: Optional[Sequence[str]] = None,
    ) -> MarketSnapshot:
        df = self.warehouse.read_daily(codes=codes, start_date=trade_date, end_date=trade_date)
        if df.empty:
            raise DataUnavailable("daily", f"warehouse has no daily data for {trade_date}")
        return MarketSnapshot(
            as_of=as_of,
            trade_date=trade_date,
            source="warehouse",
            adjustment="none",
            is_intraday=False,
            bars=tuple(self._bars(df, as_of)),
        )

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        raise DataUnavailable("realtime_price", "warehouse adapter is historical-only")

    def realtime_breadth(
        self,
        trade_date: str,
        codes: Optional[Sequence[str]] = None,
        min_coverage: int = 1000,
    ) -> Tuple[float, DataStatus]:
        raise DataUnavailable("realtime_breadth", "warehouse adapter is historical-only")

    def daily_history(self, ts_code: str, start_date: str, end_date: str) -> List[Bar]:
        df = self.warehouse.read_daily(codes=[ts_code], start_date=start_date, end_date=end_date)
        if df.empty:
            return []
        return self._bars(df, as_of=end_date)
