"""模拟券商：现金、持仓、T+1、涨跌停、费用与滑点。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from dss.data_layer.market_rules import can_buy, can_sell
from dss.data_layer.trading_calendar import TradeCalendar
from dss.ledger.fees import FeeModel


@dataclass
class SimPosition:
    ts_code: str
    entry_date: str
    entry_price: float
    qty: int
    stop_price: float
    highest_price: float
    entry_fees: float = 0.0
    name: str = ""


@dataclass(frozen=True)
class FillResult:
    ok: bool
    action: str
    ts_code: str
    trade_date: str
    price: float = 0.0
    qty: int = 0
    fees: float = 0.0
    reason: str = ""
    trade: Optional[dict] = None


class SimBroker:
    def __init__(
        self,
        initial_cash: float,
        fee_model: Optional[FeeModel] = None,
        slippage_bps: float = 5.0,
        calendar: Optional[TradeCalendar] = None,
    ):
        self.cash = float(initial_cash)
        self.initial_cash = float(initial_cash)
        self.fee_model = fee_model or FeeModel()
        self.slippage_bps = slippage_bps
        self.calendar = calendar
        self.positions: Dict[str, SimPosition] = {}
        self.trades: List[dict] = []
        self.fills: List[FillResult] = []

    def _slip(self, price: float, side: str) -> float:
        factor = 1 + self.slippage_bps / 10_000.0 if side == "buy" else 1 - self.slippage_bps / 10_000.0
        return round(price * factor, 4)

    def buy(
        self,
        trade_date: str,
        ts_code: str,
        price: float,
        pre_close: float,
        qty: int,
        *,
        stop_price: float,
        name: str = "",
        volume: float = 1.0,
        suspended: bool = False,
    ) -> FillResult:
        if ts_code in self.positions:
            return FillResult(False, "buy", ts_code, trade_date, reason="已有持仓")
        ok, reason = can_buy(price, pre_close, ts_code, name, volume, suspended)
        if not ok:
            return FillResult(False, "buy", ts_code, trade_date, reason=reason)
        qty = int(qty) // 100 * 100
        if qty <= 0:
            return FillResult(False, "buy", ts_code, trade_date, reason="不足一手")
        fill_price = self._slip(price, "buy")
        fee = self.fee_model.calculate(fill_price, qty, "buy")
        cost = fill_price * qty + fee["total_fees"]
        if cost > self.cash:
            return FillResult(False, "buy", ts_code, trade_date, reason="现金不足")
        self.cash -= cost
        self.positions[ts_code] = SimPosition(
            ts_code=ts_code, entry_date=str(trade_date), entry_price=fill_price,
            qty=qty, stop_price=float(stop_price), highest_price=fill_price,
            entry_fees=fee["total_fees"], name=name,
        )
        result = FillResult(True, "buy", ts_code, trade_date, fill_price, qty, fee["total_fees"])
        self.fills.append(result)
        return result

    def sell(
        self,
        trade_date: str,
        ts_code: str,
        price: float,
        pre_close: float,
        *,
        reason: str = "SELL",
        volume: float = 1.0,
        suspended: bool = False,
    ) -> FillResult:
        pos = self.positions.get(ts_code)
        if pos is None:
            return FillResult(False, "sell", ts_code, trade_date, reason="无持仓")
        if str(pos.entry_date) >= str(trade_date):
            return FillResult(False, "sell", ts_code, trade_date, reason="T+1 限制")
        ok, why = can_sell(price, pre_close, ts_code, pos.name, volume, suspended)
        if not ok:
            return FillResult(False, "sell", ts_code, trade_date, reason=why)
        fill_price = self._slip(price, "sell")
        fee = self.fee_model.calculate(fill_price, pos.qty, "sell")
        proceeds = fill_price * pos.qty - fee["total_fees"]
        self.cash += proceeds
        cost_basis = pos.entry_price * pos.qty + pos.entry_fees
        net_pnl = proceeds - cost_basis
        trade = {
            "ts_code": ts_code,
            "buy_date": pos.entry_date,
            "sell_date": str(trade_date),
            "buy_price": pos.entry_price,
            "sell_price": fill_price,
            "qty": pos.qty,
            "fees": round(pos.entry_fees + fee["total_fees"], 2),
            "pnl": round(net_pnl, 2),
            "pnl_pct": round(net_pnl / cost_basis * 100, 3) if cost_basis > 0 else 0.0,
            "reason": reason,
        }
        self.trades.append(trade)
        del self.positions[ts_code]
        result = FillResult(True, "sell", ts_code, trade_date, fill_price, pos.qty, fee["total_fees"], reason, trade)
        self.fills.append(result)
        return result

    def mark(self, prices: Dict[str, float]) -> None:
        for code, pos in self.positions.items():
            price = float(prices.get(code) or 0)
            if price > 0:
                pos.highest_price = max(pos.highest_price, price)

    def equity(self, prices: Dict[str, float]) -> float:
        value = self.cash
        for code, pos in self.positions.items():
            value += float(prices.get(code) or pos.entry_price) * pos.qty
        return round(value, 2)
