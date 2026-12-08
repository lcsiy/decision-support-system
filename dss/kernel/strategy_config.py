"""全局/策略配置校验：策略风险不得超过全局上限。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Sequence, Tuple

from dss.domain.models import StrategyMetadata


class StrategyConfigError(ValueError):
    pass


@dataclass(frozen=True)
class GlobalRiskConfig:
    max_risk_per_trade_pct: float = 0.005
    max_hold_days: int = 10
    max_capital_weight_total: float = 1.0
    allow_clip: bool = False

    def __post_init__(self):
        if not 0 < float(self.max_risk_per_trade_pct) <= 0.05:
            raise StrategyConfigError("max_risk_per_trade_pct 必须在 (0, 0.05]")
        if int(self.max_hold_days) < 1:
            raise StrategyConfigError("max_hold_days 必须 >=1")
        if not 0 < float(self.max_capital_weight_total) <= 1:
            raise StrategyConfigError("max_capital_weight_total 必须在 (0, 1]")


@dataclass(frozen=True)
class EffectiveStrategyConfig:
    strategy_id: str
    risk_per_trade_pct: float
    capital_weight: float
    max_hold_days: int
    clipped: Tuple[str, ...] = ()


def resolve_strategy_config(
    metadata: StrategyMetadata,
    global_config: GlobalRiskConfig,
) -> EffectiveStrategyConfig:
    risk = float(metadata.risk_profile.get("risk_per_trade_pct", global_config.max_risk_per_trade_pct))
    hold = int(metadata.max_hold_days)
    clipped: List[str] = []

    if risk > global_config.max_risk_per_trade_pct:
        if not global_config.allow_clip:
            raise StrategyConfigError(
                f"{metadata.strategy_id} risk_per_trade_pct={risk} 超过全局上限 "
                f"{global_config.max_risk_per_trade_pct}"
            )
        risk = global_config.max_risk_per_trade_pct
        clipped.append("risk_per_trade_pct")
    if hold > global_config.max_hold_days:
        if not global_config.allow_clip:
            raise StrategyConfigError(
                f"{metadata.strategy_id} max_hold_days={hold} 超过全局上限 "
                f"{global_config.max_hold_days}"
            )
        hold = global_config.max_hold_days
        clipped.append("max_hold_days")
    if metadata.capital_weight > global_config.max_capital_weight_total:
        raise StrategyConfigError(
            f"{metadata.strategy_id} capital_weight={metadata.capital_weight} 超过总上限"
        )
    return EffectiveStrategyConfig(
        strategy_id=metadata.strategy_id,
        risk_per_trade_pct=risk,
        capital_weight=float(metadata.capital_weight),
        max_hold_days=hold,
        clipped=tuple(clipped),
    )


def validate_portfolio_config(
    configs: Iterable[EffectiveStrategyConfig],
    global_config: GlobalRiskConfig,
) -> None:
    configs = list(configs)
    total = sum(c.capital_weight for c in configs)
    if total > global_config.max_capital_weight_total + 1e-9:
        raise StrategyConfigError(
            f"策略 capital_weight 合计 {total:.3f} 超过上限 "
            f"{global_config.max_capital_weight_total:.3f}"
        )
    ids = [c.strategy_id for c in configs]
    if len(ids) != len(set(ids)):
        raise StrategyConfigError("策略配置重复")
