from __future__ import annotations

from typing import List, Protocol, runtime_checkable

from dss.domain.models import OrderIntent, Position


@runtime_checkable
class BrokerPort(Protocol):
    def submit(self, intent: OrderIntent) -> str:
        ...

    def cancel(self, order_id: str) -> bool:
        ...

    def positions(self) -> List[Position]:
        ...
