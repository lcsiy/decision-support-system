#!/usr/bin/env python3
"""固化 DSS 短线历史基线绩效。

三套口径：
- raw 27：trade_history 原样
- dedup 26：按 (ts_code, buy_date) 去重，保留最后一条卖出记录
- economic 28：dedup + 从 daily JSON 重建两笔被 execute_sell 吞掉的老仓
  （000524 8/21 @9.75、605338 11/4 @20.35）

同时输出：
- 逐笔单笔收益率简单相加（系统旧口径）
- 满仓滚动复利（理论值）
- 每笔 1/3 初始资金、最多 3 只并发的近似账户曲线
- 同期上证基准
"""

from __future__ import annotations

import glob
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


from dss.performance.metrics import dedup_trades  # noqa: E402,F401  (保持旧导入路径可用)


def reconstruct_missing_trades(daily_dir: Path, history: List[dict]) -> List[dict]:
    """从 daily JSON 重建被 execute_sell 吞掉的老仓。

    规则：对每个 sell_decision，找到同代码在卖出日之前最早、尚未匹配的 new_pick；
    若该 (ts_code, buy_date) 不在 trade_history 中，则补一条。
    """
    known = {(t["ts_code"], t["buy_date"]) for t in history}
    picks: List[dict] = []
    sells: List[dict] = []

    for path in sorted(glob.glob(str(daily_dir / "*_swing.json"))):
        d = load_json(Path(path))
        date = d.get("date")
        for p in d.get("new_picks", []):
            picks.append({"date": date, "ts_code": p.get("ts_code"), "entry_price": p.get("entry_price")})
        for s in d.get("pool_review", {}).get("sell_decisions", []):
            sells.append({
                "date": date,
                "ts_code": s.get("ts_code"),
                "exit_price": s.get("exit_price"),
                "pnl_pct": s.get("pnl_pct"),
                "hold_days": s.get("hold_days"),
            })

    used = set()
    missing: List[dict] = []
    for sell in sorted(sells, key=lambda s: s["date"]):
        candidates = [
            p for p in picks
            if p["ts_code"] == sell["ts_code"] and p["date"] < sell["date"]
            and (p["ts_code"], p["date"]) not in used
        ]
        if not candidates:
            continue
        pick = sorted(candidates, key=lambda p: p["date"])[0]
        used.add((pick["ts_code"], pick["date"]))
        if (pick["ts_code"], pick["date"]) in known:
            continue
        if sell["pnl_pct"] is None or pick["entry_price"] is None:
            continue
        missing.append({
            "ts_code": pick["ts_code"],
            "buy_date": pick["date"],
            "buy_price": pick["entry_price"],
            "sell_date": sell["date"],
            "sell_price": sell["exit_price"],
            "sell_reason": "RECONSTRUCTED",
            "sell_confidence": None,
            "hold_days": sell.get("hold_days"),
            "pnl_pct": sell["pnl_pct"],
            "buy_composite_score": 0.0,
            "buy_factors": {},
            "highest_reached": pick["entry_price"],
            "legacy_reconstructed": True,
        })
    return missing


def compute_metrics(trades: List[dict]) -> dict:
    pnls = [float(t["pnl_pct"]) for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    n = len(pnls)
    mean = sum(pnls) / n if n else 0.0
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n else 0.0
    t_stat = mean / se if se else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    profit_factor = sum(wins) / abs(sum(losses)) if losses and sum(losses) != 0 else float("inf")
    compound = 1.0
    for x in pnls:
        compound *= (1 + x / 100)
    return {
        "count": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "avg_pnl_pct": round(mean, 3),
        "median_pnl_pct": round(statistics.median(pnls), 3) if n else 0.0,
        "std_pnl_pct": round(sd, 3),
        "t_stat": round(t_stat, 2),
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "payoff_ratio": round(avg_win / abs(avg_loss), 3) if avg_loss else None,
        "profit_factor": round(profit_factor, 3),
        "sum_pnl_pct": round(sum(pnls), 2),
        "compound_pnl_pct": round((compound - 1) * 100, 2),
        "max_win_pct": round(max(pnls), 2) if pnls else 0.0,
        "max_loss_pct": round(min(pnls), 2) if pnls else 0.0,
    }


def equal_weight_equity(trades: List[dict], weight: float = 1.0 / 3.0) -> dict:
    """每笔占初始资金 weight 的两种口径。

    - simple_end_pct：1 + sum(pnl_pct * weight)，不把盈利再投入；
      这是历史分析里 -19.29/-17.22/-12.20 的口径。
    - compounded_end_pct：按卖出日顺序复利，每笔仍占“当前权益”的 weight。
    """
    sorted_trades = sorted(trades, key=lambda r: r["sell_date"])
    simple_end = 1.0 + sum((float(t["pnl_pct"]) / 100.0) * weight for t in sorted_trades)

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for t in sorted_trades:
        equity *= (1 + (float(t["pnl_pct"]) / 100.0) * weight)
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1)
    return {
        "weight": weight,
        "simple_end_pct": round((simple_end - 1) * 100, 2),
        "compounded_end_pct": round((equity - 1) * 100, 2),
        "max_drawdown_pct": round(max_dd * 100, 2),
    }


def benchmark(daily_dir: Path, end_date: str = "20261125") -> dict:
    rows = []
    for path in sorted(glob.glob(str(daily_dir / "*_swing.json"))):
        d = load_json(Path(path))
        date = d.get("date")
        if date and date > end_date:
            continue
        close = d.get("market_env", {}).get("sh_close")
        if close:
            rows.append((date, float(close)))
    if not rows:
        return {}
    return {
        "start_date": rows[0][0],
        "end_date": rows[-1][0],
        "start_close": rows[0][1],
        "end_close": rows[-1][1],
        "return_pct": round((rows[-1][1] / rows[0][1] - 1) * 100, 2),
    }


def main() -> int:
    pool_path = _PROJECT_ROOT / "data" / "swing" / "swing_pool.json"
    daily_dir = _PROJECT_ROOT / "data" / "swing" / "daily"
    pool = load_json(pool_path)
    history = pool.get("trade_history", [])

    dedup, duplicates = dedup_trades(history)
    missing = reconstruct_missing_trades(daily_dir, history)
    economic = sorted(dedup + missing, key=lambda r: r["sell_date"])

    result = {
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "source": str(pool_path),
        "duplicates": [
            {
                "ts_code": d["ts_code"],
                "buy_date": d["buy_date"],
                "kept_sell_date": d["kept"]["sell_date"],
                "dropped_sell_dates": [x["sell_date"] for x in d["dropped"]],
            }
            for d in duplicates
        ],
        "reconstructed_missing": missing,
        "benchmark": benchmark(daily_dir),
        "raw": compute_metrics(history),
        "dedup": compute_metrics(dedup),
        "economic": compute_metrics(economic),
        "raw_1_3_equity": equal_weight_equity(history, 1 / 3),
        "dedup_1_3_equity": equal_weight_equity(dedup, 1 / 3),
        "economic_1_3_equity": equal_weight_equity(economic, 1 / 3),
        "raw_full_compound": compute_metrics(history)["compound_pnl_pct"],
        "dedup_full_compound": compute_metrics(dedup)["compound_pnl_pct"],
        "economic_full_compound": compute_metrics(economic)["compound_pnl_pct"],
    }

    reports = _PROJECT_ROOT / "data" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    json_path = reports / "baseline_performance.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_lines = [
        "# DSS 短线历史基线绩效",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 数据源：`{pool_path}`",
        f"- 同期基准：{result['benchmark']}",
        f"- 重复组：{result['duplicates']}",
        f"- 重建老仓：{[(m['ts_code'], m['buy_date'], m['pnl_pct']) for m in missing]}",
        "",
        "| 口径 | 笔数 | 胜率 | 平均 | 简单相加 | 满仓复利 | 1/3 初始等额 | 1/3 复利 | 1/3 最大回撤 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, label in (("raw", "原始 27"), ("dedup", "去重 26"), ("economic", "经济 28")):
        m = result[key]
        eq = result[f"{key}_1_3_equity"]
        md_lines.append(
            f"| {label} | {m['count']} | {m['win_rate']}% | {m['avg_pnl_pct']}% | "
            f"{m['sum_pnl_pct']}% | {m['compound_pnl_pct']}% | {eq['simple_end_pct']}% | "
            f"{eq['compounded_end_pct']}% | {eq['max_drawdown_pct']}% |"
        )
    md_lines += [
        "",
        "> 说明：`sum_pnl_pct` 是单笔收益率简单相加，不是账户收益；"
        "`compound_pnl_pct` 是逐笔满仓滚动复利（理论值）；"
        "`1/3 初始等额` = 1 + Σ(pnl/3)，不把盈利再投入（历史分析口径）；"
        "`1/3 复利` 按卖出日顺序、每笔占当前权益 1/3；最大回撤按复利曲线。",
    ]
    md_path = reports / "baseline_performance.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print("\n".join(md_lines))
    print(f"\nJSON: {json_path}")
    print(f"Markdown: {md_path}")

    # 与本次分析结论核对（容差 0.5pp）
    expected = {
        "raw_sum": -57.87,
        "dedup_sum": -51.67,
        "economic_1_3": -12.20,
        "benchmark": -9.98,
    }
    checks = {
        "raw_sum": result["raw"]["sum_pnl_pct"],
        "dedup_sum": result["dedup"]["sum_pnl_pct"],
        "economic_1_3": result["economic_1_3_equity"]["simple_end_pct"],
        "benchmark": result["benchmark"].get("return_pct"),
    }
    mismatches = {k: (checks[k], expected[k]) for k in expected if abs(checks[k] - expected[k]) > 0.5}
    if mismatches:
        print("\n⚠️ 与历史分析口径存在差异（current, expected）：")
        for k, (cur, exp) in mismatches.items():
            print(f"  - {k}: {cur} vs {exp}")
        return 1
    print("\n✅ 基线口径与历史分析一致（容差 0.5pp）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
