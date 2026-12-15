#!/usr/bin/env python3
"""分钟数据覆盖率报告：持仓 + 当日候选是否在关键窗口被采集。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.config import Config
from dss.data_layer.minute_data_repo import MinuteDataRepository
from dss.data_layer.minute_store import MinuteStore, session_health
from dss.interface_layer.minute_collector import load_required_symbols, platform_symbols

KEY_WINDOWS = (
    ("auction", "09:25", "09:35"),
    ("exact_1430", "14:30", "14:31"),
    ("decision_1430", "14:25", "14:35"),
    ("close", "14:55", "15:01"),
)


def _normalize_time(value: str) -> str:
    text = str(value).strip()
    if len(text) == 5 and text[2] == ":":
        return text + ":00"
    return text[:8]


def build_coverage(date_str: str, required: List[Dict[str, str]], minute_dir: Path) -> Dict:
    rows = []
    repo = MinuteDataRepository(minute_dir)
    for item in required:
        code = item["ts_code"]
        df = repo.read(date_str, code)
        entry = {"ts_code": code, "name": item.get("name", ""), "file_exists": df is not None}
        if df is None:
            entry.update({"rows": 0, "unique_minutes": 0, "first": None, "last": None, "windows": {}})
            rows.append(entry)
            continue
        if "time_source" in df:
            df = df[df.time_source.isin(["quote", "legacy"])]
        if "quote_date" in df:
            df = df[df.quote_date.astype(str) == date_str]
        times = [_normalize_time(t) for t in df.get("time", pd.Series(dtype=str)).tolist()]
        times = [t for t in times if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d", t)]
        minutes = {t[:5] for t in times}
        windows = {}
        for name, start, end in KEY_WINDOWS:
            windows[name] = sum(1 for t in minutes if start <= t < end)
        entry.update({
            "rows": int(len(df)),
            "unique_minutes": len(minutes),
            "first": min(times) if times else None,
            "last": max(times) if times else None,
            "windows": windows,
        })
        rows.append(entry)

    total = len(rows)
    present = sum(1 for r in rows if r["file_exists"])
    summary = {
        "date": date_str,
        "required": total,
        "present": present,
        "coverage_rate": round(present / total * 100, 1) if total else 0.0,
        "key_windows": {
            name: {
                "covered": sum(1 for r in rows if r.get("windows", {}).get(name, 0) > 0),
                "rate": round(
                    sum(1 for r in rows if r.get("windows", {}).get(name, 0) > 0) / total * 100, 1
                ) if total else 0.0,
            }
            for name, _, _ in KEY_WINDOWS
        },
        "missing": [r["ts_code"] for r in rows if not r["file_exists"]],
    }
    return {"summary": summary, "symbols": rows}


def required_for_day(db_path, day):
    symbols, _, _ = platform_symbols(db_path, day)
    required_by_code = {s["ts_code"]: s for s in symbols}
    for prefix in ("platform_daily", "platform_latest"):
        report = Path(Config.REPORT_DIR) / f"{prefix}_{day}.json"
        if not report.exists():
            continue
        payload = json.loads(report.read_text(encoding="utf-8"))
        if payload.get("persisted") and payload.get("trade_date") == day:
            for key in ("open_positions", "signals", "buys", "sells", "daily_fills"):
                for item in payload.get(key, []):
                    required_by_code.setdefault(item["ts_code"], item)
    return list(required_by_code.values())


def main() -> int:
    parser = argparse.ArgumentParser(description="分钟数据覆盖率报告")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--pool", help="显式指定旧版持仓文件时按旧版规则检查")
    parser.add_argument("--db", default=Config.DB_PATH)
    parser.add_argument("--daily-dir", default=str(Config.SWING_DAILY_DIR))
    parser.add_argument("--minute-dir", default=str(Config.MINUTE_DATA_DIR))
    args = parser.parse_args()

    if args.pool:
        required = load_required_symbols(Path(args.pool), Path(args.daily_dir), args.date)
    else:
        required = required_for_day(args.db, args.date)
    result = build_coverage(args.date, required, Path(args.minute_dir))

    store = MinuteStore(args.minute_dir)
    sessions = {key: session_health(store, args.date, key) for key in ("morning", "afternoon")}
    if any(h["batches"] for h in sessions.values()):
        result["sessions"] = sessions

    report_dir = Path(Config.REPORT_DIR)
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"minute_coverage_{args.date}.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    s = result["summary"]
    lines = [
        f"# 分钟数据覆盖率 {args.date}",
        "",
        f"- 应有：{s['required']} 只",
        f"- 有记录：{s['present']} 只（{s['coverage_rate']}%）",
        f"- 缺失：{', '.join(s['missing']) if s['missing'] else '无'}",
        "",
        "| 关键窗口 | 覆盖 | 覆盖率 |",
        "|---|---:|---:|",
    ]
    for name, data in s["key_windows"].items():
        lines.append(f"| {name} | {data['covered']} | {data['rate']}% |")
    lines += ["", "| 代码 | 有记录 | 行数 | 唯一分钟 | 首 | 末 | 窗口 |", "|---|---:|---:|---:|---|---|---|"]
    for r in result["symbols"]:
        lines.append(
            f"| {r['ts_code']} | {'✅' if r['file_exists'] else '❌'} | {r.get('rows', 0)} | "
            f"{r.get('unique_minutes', 0)} | {r.get('first')} | {r.get('last')} | "
            f"{json.dumps(r.get('windows', {}), ensure_ascii=False)} |"
        )
    if "sessions" in result:
        lines.extend(["", "## 全市场采集（按全天计划核对）", ""])
        for label, h in zip(("上午", "下午"), sessions.values()):
            lines.append(f"- {label}快照 {h['batches']}/{h['planned']} 轮，最慢 {h['peak_seconds']:.2f} 秒，"
                         f"收到 {h['received']}/{h['expected']} 条，有效 {h['fresh']} 条，"
                         f"缺 {len(h['missing'])} 轮，快照异常 {len(h['snapshot_issues'])} 轮，"
                         f"指数异常时点 {','.join(h['index_issues']) or '无'}")
    md_path = report_dir / f"minute_coverage_{args.date}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print(f"\nJSON: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
