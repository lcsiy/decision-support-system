"""卖出链路 fail-safe：量化退出优先，LLM 异常不得回退 HOLD。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from dss.risk_management.types import ORDER_ACTION_HOLD, ORDER_ACTION_SELL, OrderIntent


@dataclass(frozen=True)
class FinalSellDecision:
    action: str
    reason: str
    source: str
    llm_overrideable: bool = False
    degraded: bool = False

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "reason": self.reason,
            "source": self.source,
            "llm_overrideable": self.llm_overrideable,
            "degraded": self.degraded,
        }


def finalize_sell_decision(
    quant: OrderIntent,
    llm_verdict: Optional[str] = None,
    llm_error: Optional[str] = None,
) -> FinalSellDecision:
    """规则卖出一律执行；LLM 只能在自己的判定路径上补充卖出。"""
    if quant.action == ORDER_ACTION_SELL:
        return FinalSellDecision(
            action=ORDER_ACTION_SELL,
            reason=quant.reason,
            source="rule",
            llm_overrideable=False,
        )

    if llm_error:
        return FinalSellDecision(
            action=ORDER_ACTION_HOLD,
            reason=f"LLM异常，量化规则HOLD: {quant.reason}",
            source="degraded",
            llm_overrideable=False,
            degraded=True,
        )

    if (llm_verdict or "").upper() == ORDER_ACTION_SELL:
        return FinalSellDecision(
            action=ORDER_ACTION_SELL,
            reason="LLM_SELL",
            source="llm",
            llm_overrideable=True,
        )

    return FinalSellDecision(
        action=ORDER_ACTION_HOLD,
        reason="LLM_HOLD" if llm_verdict else "RULE_HOLD",
        source="llm" if llm_verdict else "rule",
        llm_overrideable=True,
    )
