"""监控与告警：数据缺失、风控触发、成交异常、实盘/回测偏差。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


@dataclass(frozen=True)
class Alert:
    severity: str
    code: str
    message: str
    context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "context": self.context,
        }


def check_alerts(
    *,
    data_ok: bool = True,
    stale_data: bool = False,
    risk_triggers: Iterable[str] = (),
    execution_failures: Iterable[str] = (),
    deviation: Optional[Dict[str, Any]] = None,
    blocked_by_data: bool = False,
    data_reasons: Iterable[str] = (),
    strategy_failures: Iterable[str] = (),
    concentration_breaches: Iterable[str] = (),
) -> List[Alert]:
    alerts: List[Alert] = []
    if not data_ok:
        alerts.append(Alert("critical", "DATA_FAILURE", "数据链路异常，禁止新开仓"))
    if blocked_by_data:
        alerts.append(Alert(
            "critical", "DATA_BLOCKED",
            "关键数据不可用，按 fail-closed 禁止新开仓: " + "；".join(data_reasons),
        ))
    if stale_data:
        alerts.append(Alert("warning", "STALE_DATA", "行情日期过期/非交易日"))
    for trigger in risk_triggers:
        alerts.append(Alert("warning", "RISK_TRIGGER", f"风控触发: {trigger}"))
    for failure in execution_failures:
        alerts.append(Alert("warning", "EXECUTION_FAILURE", f"成交/执行异常: {failure}"))
    for failure in strategy_failures:
        alerts.append(Alert("critical", "STRATEGY_FAILURE", f"策略异常: {failure}"))
    for breach in concentration_breaches:
        alerts.append(Alert("warning", "CONCENTRATION_BREACH", f"集中度超限: {breach}"))
    if deviation and not deviation.get("within_tolerance", True):
        alerts.append(Alert(
            "critical", "PAPER_DEVIATION",
            f"纸面/回测偏差超阈值: {deviation.get('breaches')}",
            {"deltas": deviation.get("deltas")},
        ))
    return alerts


def write_alerts(alerts: Iterable[Alert], path: Path) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("a", encoding="utf-8") as fh:
        for alert in alerts:
            fh.write(json.dumps(alert.to_dict(), ensure_ascii=False) + "\n")
            count += 1
    return count


def trade_summary(metrics):
    if not metrics.get("count"):
        return "已平仓 0 笔 | 胜率 — | 单笔期望 —"
    return (f"已平仓 {metrics['count']} 笔 | 胜率 {metrics['win_rate']:.2f}% | "
            f"单笔期望 {metrics['avg_pnl_pct']:+.2f}%")


def build_ops_report(
    report_date: str,
    alerts: List[Alert],
    metrics: Optional[Dict[str, Any]] = None,
    positions: Optional[Dict[str, Any]] = None,
    data_audit: Optional[Dict[str, Any]] = None,
    strategy_metrics: Optional[Dict[str, Any]] = None,
) -> str:
    lines = [f"# DSS 运维日报 {report_date}", ""]
    lines.append("## 告警")
    if not alerts:
        lines.append("- 无")
    else:
        for alert in alerts:
            lines.append(f"- [{alert.severity}] {alert.code}: {alert.message}")
    lines.append("")
    if data_audit:
        lines.append("## 数据状态")
        if data_audit.get("blocked_by_data"):
            lines.append("- 状态: BLOCKED（fail-closed，禁止新开仓）")
            for reason in data_audit.get("reasons", []):
                lines.append(f"- 原因: {reason}")
        else:
            lines.append("- 状态: OK")
        for gap in data_audit.get("gaps", []):
            lines.append(f"- 非关键缺口: {gap}")
        for src in data_audit.get("sources", []):
            lines.append(
                f"- {src.get('dataset')}: source={src.get('source')} "
                f"as_of={src.get('as_of')} stale={src.get('is_stale')} "
                f"coverage={src.get('coverage')} gap={src.get('data_gap')}"
            )
        lines.append("")
    lines.append("## 绩效")
    if metrics:
        lines.append(
            f"- {trade_summary(metrics)} | "
            f"账户收益 {metrics.get('return_pct', 0):+.2f}% | 净盈亏 {metrics.get('net_pnl', 0):+,.2f} 元 | "
            f"最大回撤 {metrics.get('max_drawdown_pct', 0):.2f}%"
        )
    else:
        lines.append("- 无")
    lines.append("")
    if strategy_metrics:
        lines.append("## 分策略")
        for sid, metrics in strategy_metrics.items():
            lines.append(
                f"- {sid}: 净盈亏 {metrics.get('net_pnl', 0):+,.2f} 元 | {trade_summary(metrics)} | "
                f"最大回撤 {metrics.get('max_drawdown_pct', 0):.2f}%"
            )
        lines.append("")
    lines.append("## 持仓")
    if positions:
        for code, info in positions.items():
            lines.append(f"- {code}: {info}")
    else:
        lines.append("- 空仓")
    lines.append("")
    lines.append("> 送达由 OpenClaw cron/Feishu 负责；本文件是内容源。")
    return "\n".join(lines) + "\n"
