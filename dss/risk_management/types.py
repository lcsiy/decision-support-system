"""风险引擎共享类型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

ORDER_ACTION_SELL = "SELL"
ORDER_ACTION_HOLD = "HOLD"


@dataclass(frozen=True)
class RiskConfig:
    stop_loss_pct: float = 0.05          # 买入价下方 5%
    max_hold_days: int = 10              # 交易日
    min_profit_pct: float = 5.0          # 时间止损豁免所需浮盈
    trailing_activate_pct: float = 5.0   # 浮盈达到后启用移动止盈
    trailing_giveback_ratio: float = 1.0 / 3.0
    profit_to_loss_activate_pct: float = 3.0
    limit_down_pct: float = 0.10         # 主板；301/688 用 0.20


@dataclass(frozen=True)
class PositionSnapshot:
    ts_code: str
    entry_date: str
    entry_price: float
    current_price: float
    trade_date: str
    position_id: str = ""
    stop_price: Optional[float] = None
    highest_price: Optional[float] = None
    limit_down_price: Optional[float] = None
    suspended: bool = False
    llm_verdict: str = ""

    def stop(self, config: RiskConfig) -> float:
        return float(self.stop_price) if self.stop_price is not None else self.entry_price * (1 - config.stop_loss_pct)

    def highest(self) -> float:
        return max(float(self.highest_price or self.entry_price), self.entry_price, self.current_price)


@dataclass(frozen=True)
class OrderIntent:
    action: str
    reason: str
    quantity_pct: float = 1.0
    executable: bool = True
    deferred: bool = False
    llm_overrideable: bool = False
    notes: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "quantity_pct": self.quantity_pct,
            "executable": self.executable,
            "deferred": self.deferred,
            "llm_overrideable": self.llm_overrideable,
            "notes": self.notes,
            "metrics": self.metrics,
        }
