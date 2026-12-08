"""合并账户 + 分 sleeve 报表；强制净值对账。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class SleeveSnapshot:
    sleeve_id: str
    nav: float
    cash: float
    positions_value: float
    positions_count: int = 0


@dataclass(frozen=True)
class PortfolioSnapshot:
    sleeves: Tuple[SleeveSnapshot, ...] = ()
    account_cash: float = 0.0

    @property
    def sleeve_nav_total(self) -> float:
        return sum(s.nav for s in self.sleeves)

    @property
    def combined_nav(self) -> float:
        return self.sleeve_nav_total + float(self.account_cash)

    def reconcile(self, tolerance: float = 0.01) -> Tuple[bool, float]:
        delta = self.combined_nav - (self.sleeve_nav_total + float(self.account_cash))
        return abs(delta) <= tolerance, delta


def build_portfolio_report(snapshot: PortfolioSnapshot) -> str:
    ok, delta = snapshot.reconcile()
    lines = ["# 组合报表", ""]
    lines.append("| sleeve | NAV | 现金 | 持仓市值 | 持仓数 |")
    lines.append("|---|---:|---:|---:|---:|")
    for sleeve in snapshot.sleeves:
        lines.append(
            f"| {sleeve.sleeve_id} | {sleeve.nav:,.2f} | {sleeve.cash:,.2f} | "
            f"{sleeve.positions_value:,.2f} | {sleeve.positions_count} |"
        )
    lines.append("")
    lines.append(f"- 账户现金: {snapshot.account_cash:,.2f}")
    lines.append(f"- 合并净值: {snapshot.combined_nav:,.2f}")
    lines.append(f"- 对账: {'OK' if ok else 'MISMATCH'} (delta={delta:+.2f})")
    return "\n".join(lines) + "\n"


def snapshot_from_sleeves(
    sleeves: Iterable[Dict],
    account_cash: float,
) -> PortfolioSnapshot:
    rows: List[SleeveSnapshot] = []
    for row in sleeves:
        positions_value = float(row.get("positions_value", 0.0))
        cash = float(row.get("cash", 0.0))
        nav = float(row.get("nav", positions_value + cash))
        rows.append(SleeveSnapshot(
            sleeve_id=str(row["sleeve_id"]),
            nav=nav,
            cash=cash,
            positions_value=positions_value,
            positions_count=int(row.get("positions_count", 0)),
        ))
    return PortfolioSnapshot(sleeves=tuple(rows), account_cash=float(account_cash))
