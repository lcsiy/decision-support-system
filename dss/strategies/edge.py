"""成本感知过滤与每日/冷却预算；回测与实盘共用同一实现。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


@dataclass(frozen=True)
class CostEstimate:
    cost_pct: float
    commission_pct: float
    stamp_duty_pct: float
    transfer_pct: float
    slippage_pct: float


def round_trip_cost_pct(
    notional: float = 100_000.0,
    extra_slippage_pct: float = 0.05,
) -> CostEstimate:
    """按 10 万名义金额估算买卖往返成本（含费用与额外滑点）。"""
    if notional <= 0:
        raise ValueError("notional 必须 >0")
    # 与 ledger.fees.FeeModel 同一费率口径；策略层不直接依赖账本实现
    commission_rate = 0.00025
    min_commission = 5.0
    stamp_duty_rate = 0.0005
    transfer_fee_rate = 0.00001
    qty = max(100, int(notional / 10.0 / 100) * 100)
    amount = 10.0 * qty
    buy_commission = max(amount * commission_rate, min_commission)
    sell_commission = max(amount * commission_rate, min_commission)
    stamp = amount * stamp_duty_rate
    transfer = amount * transfer_fee_rate * 2
    base = (buy_commission + sell_commission + stamp + transfer) / amount * 100
    total = base + 2 * float(extra_slippage_pct)
    return CostEstimate(
        cost_pct=round(total, 6),
        commission_pct=round((buy_commission + sell_commission) / amount * 100, 6),
        stamp_duty_pct=round(stamp / amount * 100, 6),
        transfer_pct=round(transfer / amount * 100, 6),
        slippage_pct=round(2 * float(extra_slippage_pct), 6),
    )


def edge_cost_ratio(expected_edge_pct: float, cost_pct: float) -> float:
    if cost_pct <= 0:
        return float("inf")
    return float(expected_edge_pct) / float(cost_pct)


def passes_edge_filter(expected_edge_pct: float, cost_pct: float, min_ratio: float = 2.0) -> bool:
    return edge_cost_ratio(expected_edge_pct, cost_pct) >= float(min_ratio)


@dataclass
class SignalBudget:
    """每策略每日最多 N 个新信号；同一标的 N 个交易日内冷却。"""

    max_per_day: int = 3
    cooldown_days: int = 5
    _day: str = ""
    _count: int = 0
    _recent_dates: List[str] = field(default_factory=list)
    _last_signal_date: Dict[str, str] = field(default_factory=dict)

    def restore(self, trade_date: str, sessions: List[str], history: Dict[str, str]) -> None:
        """以已落账的信号恢复预算，漏跑的交易日仍计入冷却期。"""
        self._day = trade_date
        self._recent_dates = sorted({d for d in sessions if d < trade_date})[-self.cooldown_days:] if self.cooldown_days else []
        self._recent_dates.append(trade_date)
        self._last_signal_date = dict(history)
        self._count = sum(d == trade_date for d in history.values())

    def start_day(self, trade_date: str) -> None:
        trade_date = str(trade_date)
        if trade_date == self._day:
            return
        self._day = trade_date
        self._count = 0
        if trade_date not in self._recent_dates:
            self._recent_dates.append(trade_date)
            self._recent_dates = self._recent_dates[-(self.cooldown_days + 1):]

    def allowed(self, ts_code: str) -> bool:
        if self._count >= self.max_per_day:
            return False
        last = self._last_signal_date.get(str(ts_code))
        return not (last and last in self._recent_dates)

    def consume(self, ts_code: str) -> None:
        if self._day:
            self._count += 1
            self._last_signal_date[str(ts_code)] = self._day

    @property
    def remaining(self) -> int:
        return max(0, self.max_per_day - self._count)
