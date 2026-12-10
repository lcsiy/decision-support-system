"""账户级绩效度量。

以单笔收益率序列 + 仓位权重重建资金曲线；不再把逐笔百分比相加当账户收益。
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def dedup_trades(trades: Iterable[dict]) -> Tuple[List[dict], List[dict]]:
    """按 (ts_code, buy_date) 去重，保留 sell_date 最晚的一条。"""
    grouped: Dict[Tuple[str, str], List[dict]] = {}
    for t in trades:
        key = (str(t.get("ts_code", "")), str(t.get("buy_date", "")))
        grouped.setdefault(key, []).append(t)

    dedup: List[dict] = []
    duplicates: List[dict] = []
    for key, rows in grouped.items():
        rows_sorted = sorted(rows, key=lambda r: str(r.get("sell_date", "")))
        keep = rows_sorted[-1]
        dedup.append(keep)
        if len(rows) > 1:
            duplicates.append({
                "ts_code": key[0],
                "buy_date": key[1],
                "kept": keep,
                "dropped": rows_sorted[:-1],
            })
    dedup.sort(key=lambda r: str(r.get("sell_date", "")))
    return dedup, duplicates


def _max_drawdown(equity_curve: List[float]) -> float:
    peak = 1.0
    max_dd = 0.0
    for value in equity_curve:
        peak = max(peak, value)
        max_dd = min(max_dd, value / peak - 1)
    return round(max_dd * 100, 2)


def compute_trade_metrics(
    pnls: Iterable[float],
    weight: float = 1.0 / 3.0,
    initial_equity: float = 1.0,
) -> Dict[str, Any]:
    values = [float(x) for x in pnls]
    n = len(values)
    if n == 0:
        return {
            "count": 0, "wins": 0, "losses": 0, "win_rate": 0.0,
            "avg_pnl_pct": 0.0, "median_pnl_pct": 0.0, "std_pnl_pct": 0.0,
            "t_stat": 0.0, "ci95_low": 0.0, "ci95_high": 0.0,
            "avg_win_pct": 0.0, "avg_loss_pct": 0.0, "payoff_ratio": None,
            "profit_factor": None, "sum_pnl_pct": 0.0, "full_compound_pct": 0.0,
            "equal_weight_simple_pct": 0.0, "equal_weight_compound_pct": 0.0,
            "max_drawdown_pct": 0.0, "small_sample": True,
        }

    wins = [x for x in values if x > 0]
    losses = [x for x in values if x <= 0]
    mean = sum(values) / n
    sd = statistics.stdev(values) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n > 1 else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    profit_factor = sum(wins) / abs(sum(losses)) if losses and sum(losses) != 0 else None

    full_compound = 1.0
    equal_compound = 1.0
    curve = []
    for x in values:
        full_compound *= (1 + x / 100)
        equal_compound *= (1 + x / 100 * weight)
        curve.append(equal_compound)

    return {
        "count": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2),
        "avg_pnl_pct": round(mean, 3),
        "median_pnl_pct": round(statistics.median(values), 3),
        "std_pnl_pct": round(sd, 3),
        "t_stat": round(mean / se, 2) if se > 0 else 0.0,
        "ci95_low": round(mean - 1.96 * se, 3),
        "ci95_high": round(mean + 1.96 * se, 3),
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "payoff_ratio": round(avg_win / abs(avg_loss), 3) if avg_loss else None,
        "profit_factor": round(profit_factor, 3) if profit_factor is not None else None,
        "sum_pnl_pct": round(sum(values), 2),
        "full_compound_pct": round((full_compound - 1) * 100, 2),
        "equal_weight_simple_pct": round(sum(values) * weight, 2),
        "equal_weight_compound_pct": round((equal_compound - 1) * 100, 2),
        "max_drawdown_pct": _max_drawdown(curve),
        "small_sample": n < 30,
    }


@dataclass(frozen=True)
class PerformanceReport:
    metrics: Dict[str, Any]
    benchmark_pct: Optional[float] = None
    excess_pct: Optional[float] = None
    attribution: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metrics": self.metrics,
            "benchmark_pct": self.benchmark_pct,
            "excess_pct": self.excess_pct,
            "attribution": self.attribution,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class PortfolioPerformance:
    by_strategy: Dict[str, PerformanceReport]
    combined: PerformanceReport

    def to_dict(self) -> Dict[str, Any]:
        return {
            "by_strategy": {sid: rep.to_dict() for sid, rep in self.by_strategy.items()},
            "combined": self.combined.to_dict(),
        }


class PerformanceEngine:
    """从成交/平仓记录生成账户级报告。"""

    def from_trades(
        self,
        trades: List[dict],
        *,
        weight: float = 1.0 / 3.0,
        benchmark_pct: Optional[float] = None,
        attribution: Optional[Dict[str, Any]] = None,
    ) -> PerformanceReport:
        pnls = [float(t["pnl_pct"]) for t in trades if t.get("pnl_pct") is not None]
        metrics = compute_trade_metrics(pnls, weight=weight)
        excess = (
            round(metrics["equal_weight_simple_pct"] - benchmark_pct, 2)
            if benchmark_pct is not None else None
        )
        return PerformanceReport(
            metrics=metrics,
            benchmark_pct=benchmark_pct,
            excess_pct=excess,
            attribution=attribution or {},
        )

    def from_ledger(self, conn, *, weight: float = 1.0 / 3.0, benchmark_pct: Optional[float] = None):
        rows = conn.execute(
            """
            SELECT position_id, ts_code, entry_date, exit_date, entry_price, exit_price
              FROM positions
             WHERE status = 'closed' AND duplicate_of IS NULL
               AND entry_price > 0 AND exit_price IS NOT NULL
             ORDER BY exit_date
            """
        ).fetchall()
        trades = []
        for row in rows:
            pnl = (float(row["exit_price"]) - float(row["entry_price"])) / float(row["entry_price"]) * 100
            trades.append({
                "position_id": row["position_id"],
                "ts_code": row["ts_code"],
                "entry_date": row["entry_date"],
                "exit_date": row["exit_date"],
                "pnl_pct": pnl,
            })
        return self.from_trades(trades, weight=weight, benchmark_pct=benchmark_pct)

    def from_trades_by_strategy(
        self,
        trades: List[dict],
        *,
        weight: float = 1.0 / 3.0,
        benchmark_pct: Optional[float] = None,
    ) -> PortfolioPerformance:
        grouped: Dict[str, List[dict]] = {}
        for trade in trades:
            sid = str(trade.get("strategy_id") or "swing-legacy")
            grouped.setdefault(sid, []).append(trade)
        by_strategy = {
            sid: self.from_trades(rows, weight=weight, benchmark_pct=benchmark_pct)
            for sid, rows in sorted(grouped.items())
        }
        combined = self.from_trades(trades, weight=weight, benchmark_pct=benchmark_pct)
        return PortfolioPerformance(by_strategy=by_strategy, combined=combined)

    def from_ledger_by_strategy(
        self,
        conn,
        *,
        weight: float = 1.0 / 3.0,
        benchmark_pct: Optional[float] = None,
    ) -> PortfolioPerformance:
        rows = conn.execute(
            """
            SELECT p.position_id, p.ts_code, p.strategy_id, p.sleeve_id,
                   p.entry_date, p.exit_date, p.entry_price, p.exit_price,
                   COALESCE((SELECT SUM(f.fees + f.slippage) FROM fills f
                              WHERE f.position_id = p.position_id), 0) AS costs
              FROM positions p
             WHERE p.status = 'closed' AND p.duplicate_of IS NULL
               AND p.entry_price > 0 AND p.exit_price IS NOT NULL
             ORDER BY p.exit_date
            """
        ).fetchall()
        trades = []
        for row in rows:
            keys = set(row.keys())
            pnl = (float(row["exit_price"]) - float(row["entry_price"])) / float(row["entry_price"]) * 100
            trades.append({
                "position_id": row["position_id"],
                "ts_code": row["ts_code"],
                "strategy_id": row["strategy_id"] if "strategy_id" in keys else "swing-legacy",
                "sleeve_id": row["sleeve_id"] if "sleeve_id" in keys else "swing-legacy",
                "entry_date": row["entry_date"],
                "exit_date": row["exit_date"],
                "pnl_pct": pnl,
                "costs": float(row["costs"] or 0),
            })
        return self.from_trades_by_strategy(trades, weight=weight, benchmark_pct=benchmark_pct)
