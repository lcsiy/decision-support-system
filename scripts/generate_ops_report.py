#!/usr/bin/env python3
"""生成 DSS 运维日报（内容源；送达由 OpenClaw cron/Feishu 负责）。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.application.data_audit import audit_from_warehouse, audit_summary
from dss.config import Config
from dss.data_layer.warehouse import Warehouse
from dss.governance.monitoring import Alert, build_ops_report, check_alerts, write_alerts
from dss.performance.metrics import PerformanceEngine
from dss.performance.observations import read_observations, read_identities
from dss.performance.monitor import continuous_report, render
from dss.ops.close_sync import sync_day, sync_calendar
from dss.data_layer.batch_client import TushareBatchClient


def is_trading_day(day, *, refresh=False):
    path = Config.DATA_DIR / "warehouse" / "market.db"
    if path.exists():
        wh = Warehouse.read_only(path)
        try:
            if wh.has("trade_cal", "cal_date", day):
                return bool(int(wh.conn.execute("SELECT is_open FROM trade_cal WHERE cal_date=?", (day,)).fetchone()[0]))
        finally:
            wh.close()
    if refresh:
        wh = Warehouse(path)
        try:
            return sync_calendar(wh, TushareBatchClient(warehouse=wh), day)
        finally:
            wh.close()
    return None


def holding_days(path, entry, day):
    """交易日历按自然日逐行存储。日期缺口不能靠每日运行次数补齐。"""
    if not path.is_file():
        return None
    warehouse = Warehouse.read_only(path)
    try:
        rows = dict(warehouse.conn.execute(
            "SELECT cal_date,is_open FROM trade_cal WHERE cal_date>? AND cal_date<=?", (entry, day)))
        length = (datetime.strptime(day, "%Y%m%d") - datetime.strptime(entry, "%Y%m%d")).days
        if len(rows) != length or any(str(v) not in {"0", "1"} for v in rows.values()):
            return None
        return sum(int(v) for v in rows.values())
    except (ValueError, sqlite3.Error):
        return None
    finally:
        warehouse.close()


def _publish(path, content):
    temp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temp.write_text(content, encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def performance_report(points, day, report_dir, validation_dir, identities=None):
    def reference(run):
        path = validation_dir / "references" / (run + ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    summary = continuous_report(points, day, identities or {}, reference)
    report_dir.mkdir(parents=True, exist_ok=True)
    _publish(report_dir / f"performance_{day}.json",
             json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    if summary["forward"]:
        def save_window(folder, key, forward, **metadata):
            record = validation_dir/folder/key/(forward["start"]+".json")
            record.parent.mkdir(parents=True, exist_ok=True)
            if not record.exists() or json.loads(record.read_text())["end"] <= forward["end"]:
                _publish(record, json.dumps(dict(forward, run_id=key, **metadata),
                                            ensure_ascii=False, allow_nan=False, indent=2)+"\n")

        save_window("forward", summary["run_id"], summary["forward"], reference=summary["reference"])
        for sid, row in summary["strategies"].items():
            save_window("strategy_forward", row["validation_id"], row, strategy_id=sid)
    year, week, _ = datetime.strptime(day, "%Y%m%d").isocalendar()
    weekly = report_dir / f"performance_weekly_{year}-W{week:02}.md"
    # 补出旧日报不能回退同一周已生成的新报告。
    if not weekly.exists() or weekly.read_text(encoding="utf-8").splitlines()[0][-8:] <= day:
        _publish(weekly, render(summary, detailed=True))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="DSS 运维日报")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--sync-close", action="store_true", help="盘后增量补齐行情并报告缺口")
    args = parser.parse_args()
    datetime.strptime(args.date, "%Y%m%d")

    report = PerformanceEngine().from_trades([])
    path = Config.REPORT_DIR / f"platform_latest_{args.date}.json"
    if not path.exists():
        path = Config.REPORT_DIR / f"platform_daily_{args.date}.json"
    latest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    now = datetime.now()
    calendar_error = None
    try:
        trading = is_trading_day(args.date, refresh=args.sync_close or (
            Config.TRADING_MODE == "paper" and args.date == now.strftime("%Y%m%d")))
    except Exception as exc:
        trading, calendar_error = None, type(exc).__name__
    expected = Config.TRADING_MODE == "paper" and trading is True
    risk_triggers = [latest["risk_pause"]] if latest.get("risk_pause") else []
    failed = [f for f in latest.get("failures", []) if f.get("stage") != "allocation"]
    confirmed = False
    strategy_metrics = {}
    positions = {}
    points = []
    identities = {}
    identity_error = None
    db_path = Path(Config.DB_PATH)
    if db_path.exists():
        conn = sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN")
            perf = PerformanceEngine().from_ledger_by_strategy(
                conn, initial_equity=Config.ACCOUNT_EQUITY, as_of=args.date)
            points = read_observations(conn, args.date)
            try:
                identities = read_identities(conn, args.date, Config.DATA_DIR/"validation")
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                identity_error = type(exc).__name__
            strategy_metrics = {
                sid: rep.metrics for sid, rep in perf.by_strategy.items()
            }
            report = perf.combined
            confirmed = bool(conn.execute(
                "SELECT 1 FROM equity_snapshots WHERE snapshot_date=?", (args.date,)
            ).fetchone())
            open_rows = conn.execute(
                """
                SELECT ts_code, strategy_id, sleeve_id, entry_price, quantity, entry_date
                  FROM positions p
                 WHERE entry_date<=? AND (exit_date IS NULL OR exit_date>?)
                   AND status!='cancelled' AND legacy=0 AND strategy_id!='swing-legacy'
                 ORDER BY entry_date, position_id
                """, (args.date, args.date)
            ).fetchall()
            for row in open_rows:
                key = f"{row['ts_code']} ({row['strategy_id']})"
                held = holding_days(Config.DATA_DIR/"warehouse/market.db", row["entry_date"], args.date)
                positions[key] = {
                    "buy_price": row["entry_price"],
                    "qty": row["quantity"],
                    "hold_days": held if held is not None else "交易日历不完整",
                }
        finally:
            conn.close()

    sync_error = ""
    pending = ""
    empty_auxiliary = []
    if trading and (args.sync_close or (expected and args.date == now.strftime("%Y%m%d") and now.strftime("%H%M") >= "1515")):
        try:
            close_warehouse = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
            try:
                result = sync_day(close_warehouse, TushareBatchClient(warehouse=close_warehouse), args.date)
                empty_auxiliary = result.get("empty_auxiliary", [])
                if result["status"] == "pending":
                    pending = result["dataset"]
                elif result["pending_auxiliary"]:
                    pending = ", ".join(result["pending_auxiliary"])
            finally:
                close_warehouse.close()
        except Exception as exc:
            sync_error = type(exc).__name__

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
    if trading is None:
        alerts.append(Alert("warning", "CALENDAR_UNKNOWN",
                            f"交易日历不可用，无法判断是否漏跑 · {calendar_error or '缺少日期'}"))
    if expected and not (confirmed and latest.get("persisted")):
        alerts.append(Alert("critical", "MISSING_RUN", f"{args.date} 未找到当天模拟决策与净值，请检查调度"))
    if latest.get("blocked_by_data"):
        alerts.append(Alert("critical", "DATA_BLOCKED", latest.get("data_error", "行情缺失")))
    if latest.get("performance_error"):
        alerts.append(Alert("warning", "PERFORMANCE_UNAVAILABLE", latest["performance_error"]))
    if sync_error:
        alerts.append(Alert("warning", "CLOSE_SYNC", sync_error))
    if pending:
        early = args.date == now.strftime("%Y%m%d") and now.hour < 16
        alerts.append(Alert("info" if early else "warning", "CLOSE_PENDING" if early else "CLOSE_SYNC",
                            f"收盘数据未就绪，等待盘后补采 · {pending}"))
    if empty_auxiliary:
        alerts.append(Alert("info", "CLOSE_EMPTY", "辅助表返回空，可能尚未发布或当日无记录 · "
                            + ", ".join(empty_auxiliary)))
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
                minute_summary += (f"\n\n{label}快照 {health['batches']}/121 轮，有效 {health['fresh']}/{health['expected']}，"
                                   f"最慢 {health['peak_seconds']:.2f} 秒。")
                if health["missing"] or health["snapshot_issues"]:
                    alerts.append(Alert("warning", "MINUTE_GAP",
                                        f"{label}快照缺 {len(health['missing'])} 轮，异常 {len(health['snapshot_issues'])} 轮，"
                                        f"指数异常时点 {','.join(health['index_issues']) or '无'}"))
            if missing:
                alerts.append(Alert("warning", "MINUTE_GAP", "14:30 缺少报价 " + "、".join(missing)))
        except Exception as exc:
            alerts.append(Alert("warning", "MINUTE_CHECK", f"分钟覆盖检查失败 {exc}"))
    performance_text = ""
    if expected or (points and points[-1]["date"] == args.date):
        try:
            if identity_error:
                raise ValueError(f"验证身份读取失败 {identity_error}")
            summary = performance_report(points, args.date, Config.REPORT_DIR, Config.DATA_DIR/"validation", identities)
            performance_text = render(summary)
            for message in summary["warnings"]:
                deviation = message in summary["deviation_alerts"]
                code = "PERFORMANCE_DEVIATION" if deviation else "PERFORMANCE_NOTE"
                alerts.append(Alert("warning" if deviation or "走弱" in message or "不足 60%" in message
                                    or "空仓" in message else "info", code, message, {"trade_date": args.date}))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            alerts.append(Alert("warning", "PERFORMANCE_UNAVAILABLE", f"绩效验证未完成 {exc}"))
    alert_path = Config.AUDIT_DIR / "alerts.jsonl"
    write_alerts(alerts, alert_path)

    content = build_ops_report(
        args.date, alerts, report.metrics, positions, data_audit, strategy_metrics,
    )
    if performance_text:
        content += "\n\n" + performance_text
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
