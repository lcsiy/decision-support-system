#!/usr/bin/env python3
"""生成 DSS 运维日报（内容源；送达由 OpenClaw cron/Feishu 负责）。"""

from __future__ import annotations

import argparse
import json
import sys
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
from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.data_layer.batch_client import TushareBatchClient


def main() -> int:
    parser = argparse.ArgumentParser(description="DSS 运维日报")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--sync-close", action="store_true", help="盘后增量补齐行情并报告缺口")
    args = parser.parse_args()

    report = PerformanceEngine().from_trades([])
    path = Config.REPORT_DIR / f"platform_daily_{args.date}.json"
    latest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    expected = Config.TRADING_MODE == "paper"
    risk_triggers = [latest["risk_pause"]] if latest.get("risk_pause") else []
    failed = [f for f in latest.get("failures", []) if f.get("stage") != "allocation"]
    confirmed = False
    strategy_metrics = {}
    positions = {}
    db_path = Path(Config.DB_PATH)
    if db_path.exists():
        from dss.ledger.db import init_db

        conn = init_db(db_path)
        try:
            perf = PerformanceEngine().from_ledger_by_strategy(conn, initial_equity=Config.ACCOUNT_EQUITY)
            strategy_metrics = {
                sid: rep.metrics for sid, rep in perf.by_strategy.items()
            }
            report = perf.combined
            confirmed = bool(conn.execute(
                "SELECT 1 FROM equity_snapshots WHERE snapshot_date=?", (args.date,)
            ).fetchone())
            open_rows = conn.execute(
                """
                SELECT ts_code, strategy_id, sleeve_id, entry_price, quantity, hold_days_trading
                  FROM positions
                 WHERE status = 'open' AND legacy=0 AND strategy_id!='swing-legacy'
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

    sync_error = ""
    now = datetime.now()
    if args.sync_close or (expected and args.date == now.strftime("%Y%m%d") and now.strftime("%H%M") >= "1515"):
        try:
            close_warehouse = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
            try:
                adapter = PlatformMarketDataAdapter(close_warehouse, TushareBatchClient(warehouse=close_warehouse))
                result = adapter.sync_up_to(args.date)
                sync_error = str(result["errors"]) if result.get("errors") else ""
            finally:
                close_warehouse.close()
        except Exception as exc:
            sync_error = str(exc)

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
        data_ok=not expected or confirmed,
        stale_data=expected and latest.get("trade_date") != args.date,
        risk_triggers=risk_triggers,
        execution_failures=[str(f) for f in failed],
        blocked_by_data=bool(data_audit and data_audit.get("blocked_by_data")),
        data_reasons=(data_audit or {}).get("reasons", []),
    )
    if expected and not (confirmed and latest.get("persisted")):
        alerts.append(Alert("critical", "MISSING_RUN", f"{args.date} 未找到当天模拟决策与净值，请检查调度"))
    if latest.get("blocked_by_data"):
        alerts.append(Alert("critical", "DATA_BLOCKED", latest.get("data_error", "行情缺失")))
    if sync_error:
        alerts.append(Alert("warning", "CLOSE_SYNC", sync_error))
    if Config.TRADING_MODE == "off":
        alerts.append(Alert("info", "MODE_OFF", "TRADING_MODE=off：只报告不交易"))
    minute_summary = ""
    if expected and db_path.exists():
        from scripts.minute_coverage_report import build_coverage, required_for_day

        try:
            required = required_for_day(db_path, args.date)
            coverage = build_coverage(args.date, required, Config.MINUTE_DATA_DIR)
            missing = [r["ts_code"] for r in coverage["symbols"] if not r["windows"].get("exact_1430")]
            if required:
                minute_summary = f"14:30 持仓及信号分钟覆盖 {len(required)-len(missing)}/{len(required)}"
            from dss.data_layer.minute_store import MinuteStore, session_health
            store = MinuteStore(Config.MINUTE_DATA_DIR)
            for period, label in (("morning", "上午"), ("afternoon", "下午")):
                health = session_health(store, args.date, period)
                if health["missing"] or health["incomplete"] or health["thin_bars"]:
                    alerts.append(Alert("warning", "MINUTE_GAP",
                                        f"{label}缺 {len(health['missing'])} 轮，异常 {len(health['incomplete'])} 轮，股票分钟线不足 {len(health['thin_bars'])} 轮"))
            if missing:
                alerts.append(Alert("warning", "MINUTE_GAP", "14:30 缺少报价 " + "、".join(missing)))
        except Exception as exc:
            alerts.append(Alert("warning", "MINUTE_CHECK", f"分钟覆盖检查失败 {exc}"))
    alert_path = Config.AUDIT_DIR / "alerts.jsonl"
    write_alerts(alerts, alert_path)

    content = build_ops_report(
        args.date, alerts, report.metrics, positions, data_audit, strategy_metrics,
    )
    if minute_summary:
        content += f"\n\n{minute_summary}\n"
    report_dir = Config.REPORT_DIR
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"ops_report_{args.date}.md"
    report_path.write_text(content, encoding="utf-8")

    print(content)
    print(f"Alerts: {alert_path}")
    print(f"Report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
