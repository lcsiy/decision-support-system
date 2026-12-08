"""共享账户的 sleeve 子账本：虚拟现金/持仓，互不串账。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping

from dss.domain.models import Position, PositionStatus, Trade


@dataclass
class _SleeveState:
    cash: float
    positions: Dict[str, Dict] = field(default_factory=dict)


class SleeveSubledger:
    def __init__(self, initial_cash_by_sleeve: Mapping[str, float]):
        self._state: Dict[str, _SleeveState] = {
            sid: _SleeveState(cash=float(cash))
            for sid, cash in initial_cash_by_sleeve.items()
        }

    def _bucket(self, sleeve_id: str) -> _SleeveState:
        if sleeve_id not in self._state:
            raise KeyError(f"未知 sleeve: {sleeve_id}")
        return self._state[sleeve_id]

    def apply_fill(self, trade: Trade) -> None:
        bucket = self._bucket(trade.sleeve_id)
        notional = float(trade.price) * int(trade.qty)
        if trade.side == "buy":
            bucket.cash -= notional + float(trade.fees)
            pos = bucket.positions.setdefault(trade.position_id, {
                "ts_code": trade.ts_code, "qty": 0, "entry_price": 0.0,
                "entry_date": trade.trade_date,
            })
            old_qty = int(pos["qty"])
            new_qty = old_qty + int(trade.qty)
            pos["entry_price"] = (
                (old_qty * float(pos["entry_price"])) + notional
            ) / new_qty
            pos["qty"] = new_qty
        else:
            pos = bucket.positions.get(trade.position_id)
            if pos is None:
                raise ValueError(f"{trade.sleeve_id} 无仓位 {trade.position_id}")
            if int(trade.qty) > int(pos["qty"]):
                raise ValueError("卖出超过 sleeve 持仓")
            pos["qty"] = int(pos["qty"]) - int(trade.qty)
            bucket.cash += notional - float(trade.fees)
            if int(pos["qty"]) == 0:
                bucket.positions.pop(trade.position_id, None)

    def cash(self, sleeve_id: str) -> float:
        return float(self._bucket(sleeve_id).cash)

    def positions(self, sleeve_id: str) -> List[Position]:
        bucket = self._bucket(sleeve_id)
        return [
            Position(
                position_id=pid, strategy_id="", sleeve_id=sleeve_id,
                ts_code=row["ts_code"], qty=int(row["qty"]),
                entry_price=float(row["entry_price"]), entry_date=row["entry_date"],
                status=PositionStatus.OPEN,
            )
            for pid, row in bucket.positions.items()
            if int(row["qty"]) > 0
        ]

    def nav(self, prices: Mapping[str, float]) -> Dict[str, float]:
        out = {}
        for sid, bucket in self._state.items():
            value = bucket.cash
            for row in bucket.positions.values():
                price = prices.get(row["ts_code"])
                if price is None:
                    raise ValueError(f"{row['ts_code']} 缺少价格")
                value += int(row["qty"]) * float(price)
            out[sid] = value
        return out
