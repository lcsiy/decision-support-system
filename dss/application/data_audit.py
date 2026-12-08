"""数据状态审计：解释“为什么今天没有交易”。

关键数据缺失/过期/覆盖不足一律 blocked，禁止降级到 T-1 或缓存值。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from dss.data_layer.data_status import DataStatus

# 默认必须通过的实时/交易状态数据
DEFAULT_REQUIRED_DATASETS: Tuple[str, ...] = (
    "realtime_price",
    "realtime_breadth",
    "trade_calendar",
    "trading_status",
    "position",
)


@dataclass(frozen=True)
class DataAudit:
    trade_date: str
    statuses: Tuple[DataStatus, ...] = ()
    blocked_by_data: bool = False
    reasons: Tuple[str, ...] = ()
    gaps: Tuple[str, ...] = ()
    required: Tuple[str, ...] = DEFAULT_REQUIRED_DATASETS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_date": self.trade_date,
            "blocked_by_data": self.blocked_by_data,
            "reasons": list(self.reasons),
            "gaps": list(self.gaps),
            "required": list(self.required),
            "statuses": [s.to_dict() for s in self.statuses],
        }


def build_data_audit(
    trade_date: str,
    statuses: Iterable[DataStatus],
    required: Sequence[str] = DEFAULT_REQUIRED_DATASETS,
) -> DataAudit:
    status_list = tuple(statuses)
    by_dataset = {s.dataset: s for s in status_list}
    reasons: List[str] = []
    gaps: List[str] = []

    for dataset in required:
        status = by_dataset.get(dataset)
        if status is None:
            reasons.append(f"{dataset}: 缺失")
            continue
        if status.is_stale:
            reasons.append(f"{dataset}: 过期 as_of={status.as_of}")
        if status.data_gap:
            reasons.append(f"{dataset}: {status.data_gap}")
        if status.coverage is not None and status.coverage <= 0:
            reasons.append(f"{dataset}: coverage=0")

    for status in status_list:
        if status.dataset not in required and status.data_gap:
            gaps.append(f"{status.dataset}: {status.data_gap}")

    return DataAudit(
        trade_date=trade_date,
        statuses=status_list,
        blocked_by_data=bool(reasons),
        reasons=tuple(reasons),
        gaps=tuple(gaps),
        required=tuple(required),
    )


def explain_no_trade(audit: DataAudit) -> str:
    if not audit.blocked_by_data:
        return ""
    return "关键数据不可用，按 fail-closed 禁止新开仓：" + "；".join(audit.reasons)


def audit_from_warehouse(
    warehouse: Any,
    trade_date: str,
    required: Sequence[str] = DEFAULT_REQUIRED_DATASETS,
) -> Optional[DataAudit]:
    """从批量仓的 data_status 表还原当日审计；表不存在返回 None。"""
    try:
        df = warehouse.read_df("data_status", "as_of = ?", (trade_date,))
    except Exception:
        return None
    if df is None or df.empty:
        return None
    statuses: List[DataStatus] = []
    for _, row in df.iterrows():
        try:
            statuses.append(DataStatus(
                dataset=str(row["dataset"]),
                as_of=str(row["as_of"]),
                source=str(row["source"]),
                is_stale=bool(int(row["is_stale"] or 0)),
                coverage=int(row["coverage"]) if row["coverage"] is not None else None,
                data_gap=row["data_gap"] if row["data_gap"] is not None else None,
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return build_data_audit(trade_date, statuses, required=required)


def audit_summary(audit: DataAudit) -> Dict[str, Any]:
    return {
        "trade_date": audit.trade_date,
        "blocked_by_data": audit.blocked_by_data,
        "reasons": list(audit.reasons),
        "gaps": list(audit.gaps),
        "sources": [
            {
                "dataset": s.dataset,
                "as_of": s.as_of,
                "source": s.source,
                "is_stale": s.is_stale,
                "coverage": s.coverage,
                "data_gap": s.data_gap,
            }
            for s in audit.statuses
        ],
    }
