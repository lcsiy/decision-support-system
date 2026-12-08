#!/usr/bin/env python3
"""生成 DSS 运维日报（内容源；送达由 OpenClaw cron/Feishu 负责）。"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from typing import Optional
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.application.data_audit import audit_from_warehouse, audit_summary
from dss.config import Config
from dss.data_layer.warehouse import Warehouse
from dss.governance.monitoring import Alert, build_ops_report, check_alerts, write_alerts
from dss.performance.metrics import PerformanceEngine
from scripts.baseline_performance import dedup_trades


def latest_daily(daily_dir: Path, report_dir: Optional[Path] = None):
    candidates = []
    if report_dir is not None:
        for path in sorted(glob.glob(str(report_dir / "platform_daily_*.json"))):
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            d = str(data.get("trade_date") or "")
            if d:
                candidates.append((d, Path(path), data))
    for path in sorted(glob.glob(str(daily_dir / "*_swing.json"))):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        d = str(data.get("date") or "")
        if d:
            candidates.append((d, Path(path), data))
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: item[0])
    _, path, data = candidates[-1]
    return path, data


def main() -> int:
    parser = argparse.ArgumentParser(description="DSS 运维日报")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    args = parser.parse_args()

    pool_path = _PROJECT_ROOT / "data" / "swing" / "swing_pool.json"
    history = json.loads(pool_path.read_text(encoding="utf-8")).get("trade_history", []) if pool_path.exists() else []
    history, _ = dedup_trades(history)
    report = PerformanceEngine().from_trades(history, weight=1 / 3, benchmark_pct=None)

    latest_path, latest = latest_daily(
        _PROJECT_ROOT / "data" / "swing" / "daily",
        _PROJECT_ROOT / "data" / "reports",
    )
    off_mode = Config.TRADING_MODE == "off"
    # off 模式不写每日决策快照，缺 daily 是预期，不应报 stale
    data_ok = latest is not None or off_mode
    latest_date = str((latest or {}).get("trade_date") or (latest or {}).get("date") or "")
    stale = bool(latest_date and latest_date < args.date and not off_mode)
    risk_triggers = []
    if latest:
        for sell in latest.get("pool_review", {}).get("sell_decisions", []):
            if str(sell.get("reason", "")).startswith("RULE_"):
                risk_triggers.append(f"{sell.get('ts_code')} {sell.get('reason')}")

    strategy_metrics = {}
    positions = {}
    db_path = Path(Config.DB_PATH)
    if db_path.exists():
        from dss.ledger.db import connect

        conn = connect(db_path)
        try:
            perf = PerformanceEngine().from_ledger_by_strategy(conn, weight=1 / 3)
            strategy_metrics = {
                sid: rep.metrics for sid, rep in perf.by_strategy.items()
            }
            if perf.combined.metrics.get("count", 0) > 0:
                report = perf.combined
            open_rows = conn.execute(
                """
                SELECT ts_code, strategy_id, sleeve_id, entry_price, quantity, hold_days_trading
                  FROM positions
                 WHERE status = 'open'
                 ORDER BY entry_date, position_id
                """
            ).fetchall()
            for row in open_rows:
                key = f"{row['ts_code']} ({row['strategy_id']})"
                positions[key] = {
                    "buy_price": row["entry_price"],
                    "qty": row["quantity"],
                    "hold_days": row["hold_days_trading"],
                }
        finally:
            conn.close()

    if not positions and pool_path.exists():
        for entry in json.loads(pool_path.read_text(encoding="utf-8")).get("pool", []):
            positions[entry.get("ts_code")] = {
                "buy_price": entry.get("buy_price"),
                "hold_days": entry.get("hold_days"),
            }

    data_audit = None
    warehouse_path = Config.DATA_DIR / "warehouse" / "market.db"
    if warehouse_path.exists():
        warehouse = Warehouse(warehouse_path)
        try:
            audit = audit_from_warehouse(warehouse, args.date)
            if audit is not None:
                data_audit = audit_summary(audit)
        finally:
            warehouse.close()

    alerts = check_alerts(
        data_ok=data_ok,
        stale_data=stale,
        risk_triggers=risk_triggers,
        execution_failures=[],
        blocked_by_data=bool(data_audit and data_audit.get("blocked_by_data")),
        data_reasons=(data_audit or {}).get("reasons", []),
    )
    if off_mode:
        alerts.append(Alert("info", "MODE_OFF", "TRADING_MODE=off：只报告不交易"))
    alert_path = Config.AUDIT_DIR / "alerts.jsonl"
    write_alerts(alerts, alert_path)

    content = build_ops_report(
        args.date, alerts, report.metrics, positions, data_audit, strategy_metrics,
    )
    report_dir = _PROJECT_ROOT / "data" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"ops_report_{args.date}.md"
    report_path.write_text(content, encoding="utf-8")

    print(content)
    print(f"Alerts: {alert_path}")
    print(f"Report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
