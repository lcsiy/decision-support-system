"""数据可用性状态与关键数据失败类型。

关键数据（实时价格/宽度/指数/交易状态/涨跌停/停牌/持仓/成交）失败必须
fail-closed：禁止新开仓，不得回退 T-1 或缓存值。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Optional


class DataUnavailable(RuntimeError):
    """关键数据不可用/过期/覆盖不足。"""

    def __init__(self, dataset: str, reason: str, status: Optional["DataStatus"] = None):
        self.dataset = dataset
        self.reason = reason
        self.status = status
        super().__init__(f"{dataset} 不可用: {reason}")


class StaleDataError(DataUnavailable):
    """关键数据时间戳过期。"""


class PermissionMissing(DataUnavailable):
    """Tushare 权限/积分不足。"""


@dataclass(frozen=True)
class DataStatus:
    dataset: str
    as_of: str
    source: str
    is_stale: bool = False
    coverage: Optional[int] = None
    data_gap: Optional[str] = None
    fallback_allowed: bool = False
    detail: Dict[str, Any] = field(default_factory=dict)
    checked_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def __post_init__(self):
        # 关键数据的 fallback 永远不允许；构造时强制
        if self.fallback_allowed:
            raise ValueError("critical DataStatus 不允许 fallback_allowed=True")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset": self.dataset,
            "as_of": self.as_of,
            "source": self.source,
            "is_stale": self.is_stale,
            "coverage": self.coverage,
            "data_gap": self.data_gap,
            "fallback_allowed": self.fallback_allowed,
            "detail": self.detail,
            "checked_at": self.checked_at,
        }


CRITICAL_DATASETS = {
    "realtime_price",
    "realtime_breadth",
    "index_realtime",
    "trade_calendar",
    "trading_status",
    "limit_status",
    "suspend_status",
    "position",
    "stop",
    "fills",
    "available_qty",
}


def require_critical(status: Optional[DataStatus], dataset: str) -> None:
    """关键数据校验：缺失/过期/覆盖不足直接抛错。"""
    if status is None:
        raise DataUnavailable(dataset, "no DataStatus")
    if status.is_stale:
        raise StaleDataError(dataset, f"stale as_of={status.as_of}", status)
    if status.data_gap:
        raise DataUnavailable(dataset, status.data_gap, status)
    if status.coverage is not None and status.coverage <= 0:
        raise DataUnavailable(dataset, "coverage=0", status)
