"""Paper 模式：真实/传入行情 + 模拟成交，并与回测指标对比偏差。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from dss.backtest.broker import FillResult, SimBroker
from dss.ledger.fees import FeeModel
from dss.performance.metrics import compute_trade_metrics


@dataclass(frozen=True)
class PaperConfig:
    initial_cash: float = 1_000_000.0
    slippage_bps: float = 5.0


class PaperSession:
    def __init__(self, config: PaperConfig | None = None, fee_model: FeeModel | None = None):
        self.config = config or PaperConfig()
        self.broker = SimBroker(
            initial_cash=self.config.initial_cash,
            fee_model=fee_model,
            slippage_bps=self.config.slippage_bps,
        )
        self.quotes: Dict[str, dict] = {}

    def update_quotes(self, trade_date: str, quotes: Dict[str, dict]) -> None:
        self.quotes = {code: dict(q) for code, q in quotes.items()}
        self.broker.mark({code: float(q.get("price", 0)) for code, q in self.quotes.items()})

    def buy(self, trade_date: str, ts_code: str, qty: int, stop_price: float) -> FillResult:
        quote = self.quotes.get(ts_code)
        if not quote:
            return FillResult(False, "buy", ts_code, trade_date, reason="无行情")
        return self.broker.buy(
            trade_date, ts_code, float(quote.get("price", 0)),
            float(quote.get("pre_close") or quote.get("price") or 0), qty,
            stop_price=stop_price, volume=float(quote.get("volume") or 1),
            suspended=bool(quote.get("suspended", False)),
        )

    def sell(self, trade_date: str, ts_code: str, reason: str = "PAPER_SELL") -> FillResult:
        quote = self.quotes.get(ts_code)
        if not quote:
            return FillResult(False, "sell", ts_code, trade_date, reason="无行情")
        return self.broker.sell(
            trade_date, ts_code, float(quote.get("price", 0)),
            float(quote.get("pre_close") or quote.get("price") or 0),
            reason=reason, volume=float(quote.get("volume") or 1),
            suspended=bool(quote.get("suspended", False)),
        )

    def snapshot(self) -> dict:
        prices = {code: float(q.get("price", 0)) for code, q in self.quotes.items()}
        return {
            "cash": round(self.broker.cash, 2),
            "equity": self.broker.equity(prices),
            "positions": {
                code: {"qty": p.qty, "entry": p.entry_price, "highest": p.highest_price}
                for code, p in self.broker.positions.items()
            },
        }

    def metrics(self) -> dict:
        return compute_trade_metrics([t["pnl_pct"] for t in self.broker.trades])


def deviation_report(backtest_metrics: dict, paper_metrics: dict, tolerance_pct: float = 1.0) -> dict:
    keys = ("avg_pnl_pct", "win_rate", "max_drawdown_pct", "count")
    deltas = {}
    for key in keys:
        back = float(backtest_metrics.get(key, 0) or 0)
        paper = float(paper_metrics.get(key, 0) or 0)
        deltas[key] = round(paper - back, 3)
    breaches = [k for k, v in deltas.items() if k != "count" and abs(v) > tolerance_pct]
    return {
        "backtest": backtest_metrics,
        "paper": paper_metrics,
        "deltas": deltas,
        "tolerance_pct": tolerance_pct,
        "within_tolerance": len(breaches) == 0,
        "breaches": breaches,
    }
