"""组合级风险闸门（纯规则，无 I/O）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Tuple

from dss.domain.models import OrderIntent, Position


@dataclass(frozen=True)
class RiskLimits:
    max_positions: int = 6
    max_gross_exposure: float = 0.80
    max_single_position_pct: float = 0.20
    min_cash_buffer_pct: float = 0.10

    def __post_init__(self):
        if self.max_positions < 1:
            raise ValueError("max_positions 必须 >=1")
        for name in ("max_gross_exposure", "max_single_position_pct", "min_cash_buffer_pct"):
            if not 0 <= float(getattr(self, name)) <= 1:
                raise ValueError(f"{name} 必须在 0-1")


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reasons: Tuple[str, ...] = ()


class RiskManager:
    def __init__(self, limits: RiskLimits | None = None):
        self.limits = limits or RiskLimits()

    def evaluate(
        self,
        intent: OrderIntent,
        equity: float,
        cash: float,
        positions: Iterable[Position],
    ) -> RiskDecision:
        if intent.side == "sell":
            return RiskDecision(True)
        positions = list(positions)
        if equity <= 0:
            return RiskDecision(False, ("equity<=0",))
        held = {p.ts_code for p in positions}
        if intent.ts_code in held:
            return RiskDecision(False, ("already_held",))
        if len(positions) >= self.limits.max_positions:
            return RiskDecision(False, ("max_positions",))

        notional = float(intent.qty) * float(intent.price)
        if notional > equity * self.limits.max_single_position_pct:
            return RiskDecision(False, ("max_single_position",))
        gross = sum(float(p.qty) * float(p.entry_price) for p in positions)
        if gross + notional > equity * self.limits.max_gross_exposure:
            return RiskDecision(False, ("max_gross_exposure",))
        if cash - notional < equity * self.limits.min_cash_buffer_pct:
            return RiskDecision(False, ("cash_buffer",))
        return RiskDecision(True)
