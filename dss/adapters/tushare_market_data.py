from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from dss.data_layer.batch_client import TushareBatchClient
from dss.data_layer.data_status import DataStatus, DataUnavailable
from dss.domain.models import Bar, MarketSnapshot
from dss.ports.market_data import MarketDataPort


class TushareMarketDataAdapter:
    """MarketDataPort 的 Tushare 实现：批量/本地仓/实时 fail-closed。"""

    def __init__(self, client: TushareBatchClient):
        self.client = client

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
                source="daily",
                adjustment="none",
                as_of=as_of,
                ts_code=str(row.get("ts_code", "")),
            ))
        bars.sort(key=lambda b: b.trade_date)
        return bars

    def snapshot(
        self,
        trade_date: str,
        as_of: Optional[str] = None,
        codes: Optional[Sequence[str]] = None,
    ) -> MarketSnapshot:
        as_of = as_of or datetime.now().isoformat(timespec="seconds")
        df = self.client.daily_by_date(trade_date)
        if df is None or df.empty:
            raise DataUnavailable("daily", f"no daily data for {trade_date}")
        if codes:
            code_set = set(codes)
            df = df[df["ts_code"].isin(code_set)]
        bars = tuple(self._bars(df, as_of))
        return MarketSnapshot(
            as_of=as_of,
            trade_date=trade_date,
            source="daily",
            adjustment="none",
            is_intraday=False,
            bars=bars,
        )

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        return self.client.realtime_quotes(codes)

    def realtime_breadth(
        self,
        trade_date: str,
        codes: Optional[Sequence[str]] = None,
        min_coverage: int = 1000,
    ) -> Tuple[float, DataStatus]:
        return self.client.realtime_breadth(trade_date, codes=codes, min_coverage=min_coverage)

    def daily_history(self, ts_code: str, start_date: str, end_date: str) -> List[Bar]:
        df = self.client.daily_by_code(ts_code, start_date, end_date)
        if df is None or df.empty:
            return []
        return self._bars(df, as_of=end_date)
