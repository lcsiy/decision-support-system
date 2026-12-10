"""账户级 kill switch：回撤、连续亏损、数据异常。

触发后不自动恢复；必须显式 reset 并记录原因。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple


@dataclass(frozen=True)
class AccountState:
    equity: float
    peak_equity: float
    consecutive_losses: int = 0
    data_ok: bool = True


@dataclass(frozen=True)
class AccountDecision:
    triggered: bool
    action: str
    reasons: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"triggered": self.triggered, "action": self.action, "reasons": list(self.reasons)}


class AccountKillSwitch:
    def __init__(
        self,
        max_drawdown_pct: float = 0.10,
        max_consecutive_losses: int = 5,
    ):
        self.max_drawdown_pct = max_drawdown_pct
        self.max_consecutive_losses = max_consecutive_losses
        self._triggered = False
        self._reasons: List[str] = []

    @property
    def is_triggered(self) -> bool:
        return self._triggered

    def evaluate(self, state: AccountState) -> AccountDecision:
        reasons: List[str] = []
        if state.peak_equity > 0:
            drawdown = (state.peak_equity - state.equity) / state.peak_equity
            if drawdown >= self.max_drawdown_pct:
                reasons.append(f"账户回撤 {drawdown * 100:.1f}% >= {self.max_drawdown_pct * 100:.1f}%")
        if state.consecutive_losses >= self.max_consecutive_losses:
            reasons.append(f"连续亏损 {state.consecutive_losses} 笔 >= {self.max_consecutive_losses}")
        if not state.data_ok:
            reasons.append("数据链路异常")

        if reasons:
            self._triggered = True
            self._reasons = reasons
        if self._triggered:
            return AccountDecision(True, "STOP_NEW", tuple(self._reasons))
        return AccountDecision(False, "NONE")

    def reset(self, reason: str) -> AccountDecision:
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("恢复账户风控必须给出原因")
        self._triggered = False
        self._reasons = []
        return AccountDecision(False, "RESET", (reason,))
