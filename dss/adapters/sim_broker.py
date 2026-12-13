"""模拟券商：paper/shadow 模式只记录订单，不触达外部。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from dss.domain.models import OrderIntent, Position, Trade


@dataclass
class SimBroker:
    positions_snapshot: List[Position] = field(default_factory=list)
    orders: Dict[str, OrderIntent] = field(default_factory=dict)
    cancelled: set = field(default_factory=set)

    def submit(self, intent: OrderIntent) -> str:
        order_id = f"sim-{intent.intent_id}"
        self.orders[order_id] = intent
        return order_id

    def fill_at_quote(self, order_id, *, position_id, trade_id, date, costs):
        """仅为已接收的模拟委托生成回报，成交价即决策快照价。"""
        if order_id in self.cancelled or order_id not in self.orders:
            raise ValueError("委托未接收或已撤销")
        intent = self.orders[order_id]
        return Trade(
            trade_id=trade_id, position_id=position_id, strategy_id=intent.strategy_id,
            sleeve_id=intent.sleeve_id, ts_code=intent.ts_code, side=intent.side,
            price=intent.price, qty=intent.qty, trade_date=date,
            fees=round(costs["total_fees"] - costs["slippage"], 2),
            slippage=costs["slippage"],
        )

    def cancel(self, order_id: str) -> bool:
        if order_id not in self.orders:
            return False
        self.cancelled.add(order_id)
        return True

    def positions(self) -> List[Position]:
        return list(self.positions_snapshot)
