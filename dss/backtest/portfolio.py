"""组合级回测：sleeve 权重、现金、合并净值对账。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Tuple

from dss.application.portfolio_report import PortfolioSnapshot, SleeveSnapshot
from dss.performance.metrics import compute_trade_metrics


@dataclass(frozen=True)
class SleeveBacktest:
    sleeve_id: str
    weight: float
    pnls: Tuple[float, ...] = ()
    cash: float = 0.0


@dataclass(frozen=True)
class PortfolioBacktestResult:
    sleeves: Tuple[SleeveSnapshot, ...]
    account_cash: float
    per_sleeve_metrics: Dict[str, Dict]
    combined_metrics: Dict

    @property
    def combined_nav(self) -> float:
        return sum(s.nav for s in self.sleeves) + self.account_cash

    def reconcile(self) -> Tuple[bool, float]:
        expected = sum(s.nav for s in self.sleeves) + self.account_cash
        return abs(self.combined_nav - expected) < 1e-9, self.combined_nav - expected


def run_portfolio_backtest(
    sleeves: Iterable[SleeveBacktest],
    initial_nav: float,
) -> PortfolioBacktestResult:
    sleeves = list(sleeves)
    total_weight = sum(float(s.weight) for s in sleeves)
    if total_weight > 1.0 + 1e-9:
        raise ValueError(f"sleeve 权重合计 {total_weight:.3f} > 1")
    if initial_nav <= 0:
        raise ValueError("initial_nav 必须 >0")

    rows: List[SleeveSnapshot] = []
    per_metrics: Dict[str, Dict] = {}
    all_pnls: List[float] = []
    for sleeve in sleeves:
        metrics = compute_trade_metrics(sleeve.pnls, weight=float(sleeve.weight))
        per_metrics[sleeve.sleeve_id] = metrics
        all_pnls.extend(float(x) for x in sleeve.pnls)
        sleeve_nav = float(initial_nav) * float(sleeve.weight) * (
            1 + metrics["equal_weight_compound_pct"] / 100
        )
        rows.append(SleeveSnapshot(
            sleeve_id=sleeve.sleeve_id,
            nav=sleeve_nav,
            cash=float(sleeve.cash),
            positions_value=max(0.0, sleeve_nav - float(sleeve.cash)),
            positions_count=len(sleeve.pnls),
        ))

    cash = float(initial_nav) * max(0.0, 1.0 - total_weight)
    combined = compute_trade_metrics(all_pnls, weight=1.0 / max(1, len(sleeves)))
    return PortfolioBacktestResult(
        sleeves=tuple(rows),
        account_cash=cash,
        per_sleeve_metrics=per_metrics,
        combined_metrics=combined,
    )
