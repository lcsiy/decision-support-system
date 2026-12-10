#!/usr/bin/env python3
"""分钟数据覆盖率报告：持仓 + 当日候选是否在关键窗口被采集。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.config import Config
from dss.interface_layer.minute_collector import load_required_symbols

KEY_WINDOWS = (
    ("auction", "09:25", "09:35"),
    ("decision_1430", "14:25", "14:35"),
    ("close", "14:55", "15:01"),
)


def _file_path(minute_dir: Path, date_str: str, ts_code: str) -> Path:
    return Path(minute_dir) / f"{date_str}_{ts_code.replace('.', '_')}.csv"


def _normalize_time(value: str) -> str:
    text = str(value).strip()
    if len(text) == 5 and text[2] == ":":
        return text + ":00"
    return text[:8]


def build_coverage(date_str: str, required: List[Dict[str, str]], minute_dir: Path) -> Dict:
    rows = []
    for item in required:
        code = item["ts_code"]
        path = _file_path(minute_dir, date_str, code)
        entry = {"ts_code": code, "name": item.get("name", ""), "file_exists": path.exists()}
        if not path.exists():
            entry.update({"rows": 0, "unique_minutes": 0, "first": None, "last": None, "windows": {}})
            rows.append(entry)
            continue
        try:
            df = pd.read_csv(path)
        except Exception as exc:  # noqa: BLE001
            entry.update({"rows": 0, "error": str(exc), "windows": {}})
            rows.append(entry)
            continue
        times = [_normalize_time(t) for t in df.get("time", pd.Series(dtype=str)).tolist()]
        times = [t for t in times if len(t) == 8]
        windows = {}
        for name, start, end in KEY_WINDOWS:
            windows[name] = sum(1 for t in times if start <= t < end)
        entry.update({
            "rows": int(len(df)),
            "unique_minutes": len(set(times)),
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


def main() -> int:
    parser = argparse.ArgumentParser(description="分钟数据覆盖率报告")
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--pool", default=str(Config.SWING_POOL_FILE))
    parser.add_argument("--daily-dir", default=str(Config.SWING_DAILY_DIR))
    parser.add_argument("--minute-dir", default=str(Config.MINUTE_DATA_DIR))
    args = parser.parse_args()

    required = load_required_symbols(Path(args.pool), Path(args.daily_dir), args.date)
    result = build_coverage(args.date, required, Path(args.minute_dir))

    report_dir = _PROJECT_ROOT / "data" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"minute_coverage_{args.date}.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    s = result["summary"]
    lines = [
        f"# 分钟数据覆盖率 {args.date}",
        "",
        f"- 应有：{s['required']} 只",
        f"- 有文件：{s['present']} 只（{s['coverage_rate']}%）",
        f"- 缺失：{', '.join(s['missing']) if s['missing'] else '无'}",
        "",
        "| 关键窗口 | 覆盖 | 覆盖率 |",
        "|---|---:|---:|",
    ]
    for name, data in s["key_windows"].items():
        lines.append(f"| {name} | {data['covered']} | {data['rate']}% |")
    lines += ["", "| 代码 | 文件 | 行数 | 唯一分钟 | 首 | 末 | 窗口 |", "|---|---:|---:|---:|---|---|---|"]
    for r in result["symbols"]:
        lines.append(
            f"| {r['ts_code']} | {'✅' if r['file_exists'] else '❌'} | {r.get('rows', 0)} | "
            f"{r.get('unique_minutes', 0)} | {r.get('first')} | {r.get('last')} | "
            f"{json.dumps(r.get('windows', {}), ensure_ascii=False)} |"
        )
    md_path = report_dir / f"minute_coverage_{args.date}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print(f"\nJSON: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
