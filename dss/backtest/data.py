"""Point-in-time 历史数据存储，禁止未来数据。"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional


class LookaheadError(ValueError):
    pass


class PointInTimeStore:
    def __init__(self, bars_by_symbol: Dict[str, List[dict]]):
        self._bars: Dict[str, List[dict]] = {}
        self._index: Dict[str, Dict[str, dict]] = {}
        for symbol, bars in bars_by_symbol.items():
            ordered = sorted(bars, key=lambda b: str(b["trade_date"]))
            dates = [str(b["trade_date"]) for b in ordered]
            if len(dates) != len(set(dates)):
                raise ValueError(f"{symbol} 存在重复交易日")
            self._bars[symbol] = ordered
            self._index[symbol] = {str(b["trade_date"]): b for b in ordered}

    def symbols(self) -> List[str]:
        return sorted(self._bars)

    def dates(self) -> List[str]:
        return sorted({d for idx in self._index.values() for d in idx})

    def bar(self, symbol: str, trade_date: str) -> Optional[dict]:
        return self._index.get(symbol, {}).get(str(trade_date))

    def bars_on(self, trade_date: str) -> Dict[str, dict]:
        return {
            symbol: bar
            for symbol in self.symbols()
            if (bar := self.bar(symbol, trade_date)) is not None
        }

    def history(self, symbol: str, trade_date: str, lookback: int = 60) -> List[dict]:
        bars = self._bars.get(symbol, [])
        upto = [b for b in bars if str(b["trade_date"]) <= str(trade_date)]
        return upto[-lookback:]

    def assert_no_lookahead(self, symbol: str, trade_date: str, lookback: int = 60) -> None:
        for bar in self.history(symbol, trade_date, lookback):
            if str(bar["trade_date"]) > str(trade_date):
                raise LookaheadError(f"{symbol} 历史包含未来数据 {bar['trade_date']}")
