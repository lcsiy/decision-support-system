"""订单服务：幂等提交 + 可选成交回写。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from dss.domain.models import OrderIntent, Trade
from dss.ports.broker import BrokerPort
from dss.ports.ledger import LedgerPort


@dataclass
class SubmitResult:
    intent: OrderIntent
    order_id: Optional[str] = None
    error: str = ""
    duplicate: bool = False


@dataclass
class OrderService:
    broker: BrokerPort
    ledger: Optional[LedgerPort] = None
    _submitted: Dict[str, str] = field(default_factory=dict)

    @staticmethod
    def _key(intent: OrderIntent) -> str:
        return intent.idempotency_key or intent.intent_id

    def submit(self, intent: OrderIntent) -> SubmitResult:
        key = self._key(intent)
        if key in self._submitted:
            return SubmitResult(intent=intent, order_id=self._submitted[key], duplicate=True)
        try:
            order_id = self.broker.submit(intent)
            self._submitted[key] = order_id
            return SubmitResult(intent=intent, order_id=order_id)
        except Exception as exc:  # noqa: BLE001
            return SubmitResult(intent=intent, error=str(exc))

    def submit_all(self, intents: Iterable[OrderIntent]) -> List[SubmitResult]:
        return [self.submit(intent) for intent in intents]

    def record_fill(self, trade: Trade) -> None:
        if self.ledger is None:
            raise ValueError("未配置 ledger")
        self.ledger.record_fill(trade)
