"""Sleeve 组合：权重、现金缓冲、风险预算、集中度、资金竞争排序。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

from dss.domain.models import Signal, Sleeve
from dss.domain.risk import RiskDecision


def _validate_weights(sleeves: Mapping[str, Sleeve]) -> None:
    total = sum(float(s.capital_weight) for s in sleeves.values())
    if total > 1.0 + 1e-9:
        raise ValueError(f"sleeve 权重合计 {total:.3f} > 1.0")
    for sleeve in sleeves.values():
        if sleeve.sleeve_id not in sleeves:
            raise ValueError("sleeve 映射键与 sleeve_id 不一致")


@dataclass(frozen=True)
class RebalancePlan:
    targets: Dict[str, float]
    deltas: Dict[str, float]
    constrained: bool = False
    reasons: Tuple[str, ...] = ()


class PortfolioAllocator:
    def __init__(
        self,
        sleeves: Mapping[str, Sleeve],
        cash_buffer_pct: float = 0.10,
    ):
        if not 0 <= cash_buffer_pct < 1:
            raise ValueError("cash_buffer_pct 必须在 [0,1)")
        _validate_weights(sleeves)
        self.sleeves = dict(sleeves)
        self.cash_buffer_pct = float(cash_buffer_pct)

    def target_cash(self, nav: float) -> Dict[str, float]:
        investable = float(nav) * (1 - self.cash_buffer_pct)
        return {
            sid: investable * float(sleeve.capital_weight)
            for sid, sleeve in self.sleeves.items()
        }

    def rebalance(self, nav: float, current_cash: Mapping[str, float]) -> RebalancePlan:
        targets = self.target_cash(nav)
        deltas = {sid: targets[sid] - float(current_cash.get(sid, 0.0)) for sid in targets}
        needed = sum(d for d in deltas.values() if d > 0)
        available = sum(float(current_cash.get(sid, 0.0)) for sid in self.sleeves)
        constrained = needed > available + 1e-9
        reasons = ()
        if constrained:
            reasons = (f"再平衡需资金 {needed:.2f} > 现有 {available:.2f}",)
        return RebalancePlan(targets=targets, deltas=deltas, constrained=constrained, reasons=reasons)


@dataclass(frozen=True)
class SleeveBudget:
    sleeve_id: str
    nav: float
    cash: float
    risk_budget: float
    max_position_notional: float
    tradable_cash: float


def sleeve_budget(
    sleeve: Sleeve,
    nav: float,
    cash: float,
    max_position_pct: float = 0.20,
) -> SleeveBudget:
    if nav <= 0 or cash < 0:
        raise ValueError("nav 必须>0，cash 必须>=0")
    risk_budget = float(nav) * float(sleeve.risk_budget_pct)
    max_notional = float(nav) * float(max_position_pct)
    return SleeveBudget(
        sleeve_id=sleeve.sleeve_id,
        nav=float(nav),
        cash=float(cash),
        risk_budget=risk_budget,
        max_position_notional=max_notional,
        tradable_cash=min(float(cash), max_notional),
    )


@dataclass(frozen=True)
class ConcentrationLimits:
    max_same_stock: int = 1
    max_sector_positions: int = 2
    max_correlated_positions: int = 2
    correlation_threshold: float = 0.80

    def __post_init__(self):
        for name in ("max_same_stock", "max_sector_positions", "max_correlated_positions"):
            if int(getattr(self, name)) < 0:
                raise ValueError(f"{name} 必须 >=0")


@dataclass(frozen=True)
class Candidate:
    ts_code: str
    sector: str = "unknown"
    correlation: float = 0.0


def check_concentration(
    candidate: Candidate,
    positions: Iterable[Any],
    sector_by_code: Mapping[str, str],
    limits: ConcentrationLimits | None = None,
) -> RiskDecision:
    limits = limits or ConcentrationLimits()
    positions = list(positions)
    same_code = sum(1 for p in positions if p.ts_code == candidate.ts_code)
    if same_code >= limits.max_same_stock:
        return RiskDecision(False, ("max_same_stock",))

    sector_count = sum(
        1 for p in positions if sector_by_code.get(p.ts_code, "unknown") == candidate.sector
    )
    if sector_count >= limits.max_sector_positions:
        return RiskDecision(False, ("max_sector_positions",))

    correlated = sum(
        1 for p in positions
        if float(candidate.correlation) > 0
        and getattr(p, "correlation", 0.0) > 0
        and float(getattr(p, "correlation", 0.0)) >= limits.correlation_threshold
    )
    if correlated >= limits.max_correlated_positions:
        return RiskDecision(False, ("max_correlated_positions",))
    return RiskDecision(True)


def rank_signals(
    signals: Iterable[Signal],
    registry: Any,
) -> list[Signal]:
    """资金竞争：风险调整信号强度 > 策略权重 > strategy_id。"""

    def key(signal: Signal):
        try:
            metadata = registry.get(signal.strategy_id).metadata
            weight = float(metadata.capital_weight)
        except Exception:
            weight = 0.0
        strength = float(signal.confidence) * (1.0 + weight)
        return (-strength, -weight, signal.strategy_id, signal.ts_code)

    return sorted(signals, key=key)
