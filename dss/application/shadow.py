"""新旧路径 shadow 对照：只比较信号/复核，不产生订单。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from dss.domain.legacy_swing import reviews_from_legacy, signals_from_legacy
from dss.domain.models import Signal, SignalAction, StrategyReview


@dataclass(frozen=True)
class ShadowDay:
    trade_date: str
    legacy_buys: Tuple[str, ...] = ()
    platform_buys: Tuple[str, ...] = ()
    legacy_sells: Tuple[str, ...] = ()
    platform_sells: Tuple[str, ...] = ()

    @property
    def buy_missing(self) -> Tuple[str, ...]:
        return tuple(sorted(set(self.legacy_buys) - set(self.platform_buys)))

    @property
    def buy_extra(self) -> Tuple[str, ...]:
        return tuple(sorted(set(self.platform_buys) - set(self.legacy_buys)))

    @property
    def sell_missing(self) -> Tuple[str, ...]:
        return tuple(sorted(set(self.legacy_sells) - set(self.platform_sells)))

    @property
    def sell_extra(self) -> Tuple[str, ...]:
        return tuple(sorted(set(self.platform_sells) - set(self.legacy_sells)))

    @property
    def buy_agreement(self) -> float:
        union = set(self.legacy_buys) | set(self.platform_buys)
        return 1.0 if not union else len(set(self.legacy_buys) & set(self.platform_buys)) / len(union)

    @property
    def sell_agreement(self) -> float:
        union = set(self.legacy_sells) | set(self.platform_sells)
        return 1.0 if not union else len(set(self.legacy_sells) & set(self.platform_sells)) / len(union)


@dataclass(frozen=True)
class ShadowReport:
    days: Tuple[ShadowDay, ...] = ()

    @property
    def buy_agreement(self) -> float:
        return sum(d.buy_agreement for d in self.days) / len(self.days) if self.days else 1.0

    @property
    def sell_agreement(self) -> float:
        return sum(d.sell_agreement for d in self.days) / len(self.days) if self.days else 1.0

    @property
    def days_with_legacy_buys(self) -> int:
        return sum(1 for d in self.days if d.legacy_buys)

    @property
    def days_with_platform_buys(self) -> int:
        return sum(1 for d in self.days if d.platform_buys)

    def passes(self, min_buy: float = 0.80, min_sell: float = 0.80) -> bool:
        return self.buy_agreement >= min_buy and self.sell_agreement >= min_sell


def compare_day(
    trade_date: str,
    legacy_result: Dict[str, Any],
    platform_signals: Iterable[Signal],
    platform_reviews: Iterable[StrategyReview],
) -> ShadowDay:
    legacy_signals = signals_from_legacy(legacy_result, as_of=trade_date)
    legacy_reviews = reviews_from_legacy(legacy_result, as_of=trade_date)
    return ShadowDay(
        trade_date=trade_date,
        legacy_buys=tuple(sorted(s.ts_code for s in legacy_signals if s.action == SignalAction.BUY)),
        platform_buys=tuple(sorted(s.ts_code for s in platform_signals if s.action == SignalAction.BUY)),
        legacy_sells=tuple(sorted(r.ts_code for r in legacy_reviews if r.action == SignalAction.SELL)),
        platform_sells=tuple(sorted(r.ts_code for r in platform_reviews if r.action == SignalAction.SELL)),
    )


def build_report(days: Sequence[ShadowDay]) -> str:
    report = ShadowReport(days=tuple(days))
    lines = ["# Shadow 对照报告", ""]
    lines.append(f"- 交易日数: {len(report.days)}")
    lines.append(f"- 有 legacy 买入的交易日: {report.days_with_legacy_buys}")
    lines.append(f"- 有新路径买入的交易日: {report.days_with_platform_buys}")
    lines.append(f"- 买入一致率: {report.buy_agreement:.2%}")
    lines.append(f"- 卖出一致率: {report.sell_agreement:.2%}")
    lines.append(f"- 结论: {'PASS' if report.passes() else 'FAIL（未达 80% 一致率，不切换）'}")
    lines.append("")
    lines.append("| 日期 | legacy 买 | 新路径 买 | 漏买 | 多买 | legacy 卖 | 新路径 卖 |")
    lines.append("|---|---|---|---|---|---|---|")
    for day in report.days:
        lines.append(
            f"| {day.trade_date} | {','.join(day.legacy_buys) or '-'} | "
            f"{','.join(day.platform_buys) or '-'} | {','.join(day.buy_missing) or '-'} | "
            f"{','.join(day.buy_extra) or '-'} | {','.join(day.legacy_sells) or '-'} | "
            f"{','.join(day.platform_sells) or '-'} |"
        )
    return "\n".join(lines) + "\n"


def write_report(days: Sequence[ShadowDay], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_report(days), encoding="utf-8")
    return path
