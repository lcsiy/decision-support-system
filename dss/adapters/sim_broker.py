"""模拟券商：paper/shadow 模式只记录订单，不触达外部。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from dss.domain.models import OrderIntent, Position


@dataclass
class SimBroker:
    positions_snapshot: List[Position] = field(default_factory=list)
    orders: Dict[str, OrderIntent] = field(default_factory=dict)
    cancelled: set = field(default_factory=set)

    def submit(self, intent: OrderIntent) -> str:
        order_id = f"sim-{intent.intent_id}"
        self.orders[order_id] = intent
        return order_id

    def cancel(self, order_id: str) -> bool:
        if order_id not in self.orders:
            return False
        self.cancelled.add(order_id)
        return True

    def positions(self) -> List[Position]:
        return list(self.positions_snapshot)
