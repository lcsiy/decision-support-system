"""风险预算定仓：单笔风险、单票、行业、总敞口、相关性上限。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Sequence, Tuple


@dataclass(frozen=True)
class SizingConfig:
    risk_per_trade_pct: float = 0.005     # 单笔最大亏损占权益 0.5%
    max_position_pct: float = 0.10        # 单票 10%
    max_sector_pct: float = 0.30          # 行业 30%
    max_gross_exposure: float = 0.80      # 总敞口 80%
    max_pairwise_correlation: float = 0.80


@dataclass(frozen=True)
class SizeRequest:
    equity: float
    entry_price: float
    stop_price: float
    sector_exposure: float = 0.0
    total_exposure: float = 0.0
    existing_correlations: Sequence[float] = field(default_factory=tuple)


@dataclass(frozen=True)
class SizeResult:
    approved: bool
    shares: int
    notional: float
    risk_amount: float
    risk_pct: float
    binding: str
    reasons: Tuple[str, ...] = ()

    def to_dict(self) -> Dict:
        return {
            "approved": self.approved,
            "shares": self.shares,
            "notional": round(self.notional, 2),
            "risk_amount": round(self.risk_amount, 2),
            "risk_pct": round(self.risk_pct, 3),
            "binding": self.binding,
            "reasons": list(self.reasons),
        }


class PositionSizer:
    def __init__(self, config: SizingConfig | None = None):
        self.config = config or SizingConfig()

    def size(self, request: SizeRequest, config: SizingConfig | None = None) -> SizeResult:
        cfg = config or self.config
        equity, entry, stop = float(request.equity), float(request.entry_price), float(request.stop_price)

        if equity <= 0 or entry <= 0 or stop <= 0:
            return SizeResult(False, 0, 0, 0, 0, "invalid", ("权益/价格/止损必须>0",))
        if stop >= entry:
            return SizeResult(False, 0, 0, 0, 0, "invalid", ("止损价必须低于买入价",))

        risk_per_share = entry - stop
        risk_budget = equity * cfg.risk_per_trade_pct

        by_risk = int(risk_budget // risk_per_share)
        by_position = int((equity * cfg.max_position_pct) // entry)
        by_sector = int(max(0.0, equity * cfg.max_sector_pct - float(request.sector_exposure)) // entry)
        by_gross = int(max(0.0, equity * cfg.max_gross_exposure - float(request.total_exposure)) // entry)

        max_corr = max([float(x) for x in request.existing_correlations], default=0.0)
        by_corr = by_position if max_corr <= cfg.max_pairwise_correlation else 0

        limits = {
            "risk": max(0, by_risk),
            "position": max(0, by_position),
            "sector": max(0, by_sector),
            "gross": max(0, by_gross),
            "correlation": max(0, by_corr),
        }
        binding = min(limits, key=limits.get)
        shares = limits[binding]

        if shares <= 0:
            reasons = []
            if by_sector <= 0:
                reasons.append("行业敞口已达上限")
            if by_gross <= 0:
                reasons.append("总敞口已达上限")
            if by_corr <= 0:
                reasons.append(f"相关性 {max_corr:.2f} 超过上限 {cfg.max_pairwise_correlation:.2f}")
            if by_position <= 0:
                reasons.append("单票仓位上限为0")
            if by_risk <= 0:
                reasons.append("风险预算不足以买入1股")
            return SizeResult(False, 0, 0, 0, 0, binding, tuple(reasons or ["仓位为0"]))

        notional = shares * entry
        risk_amount = shares * risk_per_share
        return SizeResult(
            approved=True,
            shares=shares,
            notional=notional,
            risk_amount=risk_amount,
            risk_pct=risk_amount / equity * 100,
            binding=binding,
        )
