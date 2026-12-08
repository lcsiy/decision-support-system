"""行情数据校验：缺失/异常一律 fail-closed。

调用方在入池、下单、评分前必须先过这里；返回 error 的行不得继续使用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dss.data_layer.trading_calendar import TradeCalendar


class DataValidationError(ValueError):
    """数据不满足可交易条件。"""

    def __init__(self, issues: Sequence["ValidationIssue"]):
        self.issues = list(issues)
        message = "; ".join(f"{i.code}: {i.message}" for i in self.issues) or "数据校验失败"
        super().__init__(message)


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    field: str = ""
    severity: str = "error"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "field": self.field,
            "severity": self.severity,
        }


def _first(row: Dict[str, Any], keys: Sequence[str], default: Any = None) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or (isinstance(value, float) and value != value):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def validate_market_row(
    row: Dict[str, Any],
    trade_date: str,
    *,
    calendar: Optional[TradeCalendar] = None,
    prev_close: Optional[float] = None,
    max_jump: float = 0.2,
    min_price: float = 0.0,
) -> List[ValidationIssue]:
    """返回所有 error 级问题；空列表 = 通过。"""
    issues: List[ValidationIssue] = []

    price = _as_float(_first(row, ("price", "current", "close", "last", "trade", "最新价"), 0.0))
    volume = _as_float(_first(row, ("volume", "vol", "成交量"), 0.0))
    amount = _as_float(_first(row, ("amount", "成交额"), 0.0))

    if price <= 0:
        issues.append(ValidationIssue("PRICE_MISSING", "价格缺失或<=0", "price"))
    elif min_price > 0 and price < min_price:
        issues.append(ValidationIssue("PRICE_TOO_LOW", f"价格 {price} 低于下限 {min_price}", "price"))

    if volume <= 0:
        issues.append(ValidationIssue("VOLUME_ZERO", "成交量为0（无量/停牌/数据缺失）", "volume"))

    if amount <= 0:
        issues.append(ValidationIssue("AMOUNT_ZERO", "成交额为0（流动性数据缺失）", "amount"))

    status = str(_first(row, ("trade_status", "status", "交易状态"), "") or "")
    if any(token in status for token in ("停牌", "suspended", "SUSPEND")):
        issues.append(ValidationIssue("SUSPENDED", f"股票停牌: {status}", "trade_status"))

    quote_date = _first(row, ("trade_date", "date", "datetime", "time"), None)
    if calendar is not None and quote_date:
        try:
            if not calendar.validate_quote_date(quote_date, trade_date):
                issues.append(ValidationIssue(
                    "STALE_QUOTE",
                    f"行情日期 {quote_date} 与交易日 {trade_date} 不一致",
                    "trade_date",
                ))
        except Exception as exc:  # noqa: BLE001 - 日期不可解析也按 stale 处理
            issues.append(ValidationIssue("STALE_QUOTE", f"行情日期无法解析: {exc}", "trade_date"))

    if prev_close and prev_close > 0 and price > 0:
        gap = price / prev_close - 1
        if abs(gap) > max_jump:
            issues.append(ValidationIssue(
                "PRICE_JUMP",
                f"价格相对前收跳变 {gap * 100:.1f}%，超过阈值 {max_jump * 100:.0f}%",
                "price",
            ))

    return issues


def is_tradable(row: Dict[str, Any], trade_date: str, **kwargs) -> Tuple[bool, List[ValidationIssue]]:
    issues = validate_market_row(row, trade_date, **kwargs)
    return (len(issues) == 0), issues


def require_tradable(row: Dict[str, Any], trade_date: str, **kwargs) -> None:
    issues = validate_market_row(row, trade_date, **kwargs)
    if issues:
        raise DataValidationError(issues)
