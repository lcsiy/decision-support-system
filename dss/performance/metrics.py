"""账户级绩效度量。

以单笔收益率序列 + 仓位权重重建资金曲线；不再把逐笔百分比相加当账户收益。
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


def balances_match(expected: float, equity: float) -> bool:
    """绝对误差上限两分。额外 1e-9 元仅吸收二进制浮点边界误差。"""
    return math.isfinite(equity) and math.isclose(expected, equity, abs_tol=0.02 + 1e-9, rel_tol=0)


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


def position_factors(conn, as_of=None):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='position_adjustments'").fetchone():
        return {}
    factors = {}
    for key, ratio in conn.execute("""SELECT position_id,ratio FROM position_adjustments
            WHERE (? IS NULL OR trade_date<=?) ORDER BY trade_date""", (as_of, as_of)):
        factors[key] = factors.get(key, 1.) * ratio
    return factors


def adjustment_value(ratio, quantity, price):
    return round((ratio - 1) * quantity * price, 2)


def ledger_trades(conn, include_legacy=False, *, archived=False, as_of=None):
    """按成交成本计算闭合交易，稳定使用卖出成交顺序统计连亏。"""
    prefix = "archive_" if archived else ""
    query = f"""
        SELECT p.*, COALESCE(f.costs,0) costs, COALESCE(f.buy_cost,0) buy_cost,
               COALESCE(f.sell_rowid,0) sell_rowid
          FROM {prefix}positions p LEFT JOIN (
              SELECT position_id, SUM(fees+slippage) costs,
                     SUM(CASE WHEN side='buy' THEN fees+slippage ELSE 0 END) buy_cost,
                     MAX(CASE WHEN side='sell' THEN rowid ELSE 0 END) sell_rowid
                FROM {prefix}fills WHERE (:end IS NULL OR replace(substr(fill_time,1,10),'-','')<=:end)
               GROUP BY position_id
          ) f ON f.position_id=p.position_id
         WHERE p.status='closed' AND p.duplicate_of IS NULL
           AND p.entry_price>0 AND p.exit_price IS NOT NULL
           AND (:end IS NULL OR p.exit_date<=:end)
           AND (:legacy OR (p.legacy=0 AND p.strategy_id!='swing-legacy'))
         ORDER BY p.exit_date, sell_rowid, p.position_id
    """
    factors = position_factors(conn, as_of) if not archived else {}
    trades = []
    for row in conn.execute(query, {"end": as_of, "legacy": int(include_legacy)}):
        t = dict(row)
        qty = t['quantity'] or 1  # 历史仅有价格的记录保留价差收益
        t["adjustment_pnl"] = adjustment_value(factors.get(t["position_id"], 1), qty, t["exit_price"])
        t['net_pnl'] = round((t['exit_price'] - t['entry_price']) * qty - t['costs'] + t["adjustment_pnl"], 2)
        t['pnl_pct'] = t['net_pnl'] / (t['entry_price'] * qty + t['buy_cost']) * 100
        trades.append(t)
    return trades


def account_metrics(values, initial):
    if not values or not initial:
        return {}
    return {
        "net_pnl": round(values[-1] - initial, 2),
        "return_pct": round(100 * (values[-1] / initial - 1), 4),
        "max_drawdown_pct": _max_drawdown([v / initial for v in values]),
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
        # 兼容仅含导入记录的旧账本。新旧混存时默认隔离旧记录。
        legacy_only = not conn.execute(
            "SELECT 1 FROM positions WHERE legacy=0 AND strategy_id!='swing-legacy' LIMIT 1"
        ).fetchone()
        return self.from_ledger_by_strategy(
            conn, weight=weight, benchmark_pct=benchmark_pct, include_legacy=legacy_only,
        ).combined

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
        include_legacy: bool = False,
        initial_equity: Optional[float] = None,
        as_of: Optional[str] = None,
    ) -> PortfolioPerformance:
        trades = ledger_trades(conn, include_legacy, as_of=as_of)
        result = self.from_trades_by_strategy(trades, weight=weight, benchmark_pct=benchmark_pct)
        if include_legacy:
            return result
        equity = list(conn.execute(
            """SELECT equity,realized_pnl,unrealized_pnl FROM equity_snapshots
            WHERE (? IS NULL OR snapshot_date<=?) ORDER BY snapshot_date""", (as_of, as_of)
        ))
        if equity and initial_equity is None:
            initial_equity = equity[0][0] - (equity[0][1] or 0) - (equity[0][2] or 0)
        series = {}
        for sid, pnl, budget in conn.execute(
                """SELECT strategy_id,net_pnl,budget FROM strategy_pnl
                WHERE (? IS NULL OR trade_date<=?) ORDER BY trade_date""", (as_of, as_of)):
            series.setdefault(sid, (budget, []))[1].append(pnl)
        for sid, (budget, profits) in series.items():
            if sid not in result.by_strategy:
                result.by_strategy[sid] = self.from_trades([])
            result.by_strategy[sid].metrics.update(account_metrics([budget+x for x in profits], budget))
        result.combined.metrics.update(account_metrics([r[0] for r in equity], initial_equity))
        for sid, report in [(None, result.combined), *result.by_strategy.items()]:
            if report.benchmark_pct is not None and "return_pct" in report.metrics:
                report = replace(report, excess_pct=round(report.metrics["return_pct"] - report.benchmark_pct, 2))
                if sid is None:
                    result = replace(result, combined=report)
                else:
                    result.by_strategy[sid] = report
            amounts = [t["net_pnl"] for t in trades if sid is None or t["strategy_id"] == sid]
            losses = -sum(v for v in amounts if v < 0)
            report.metrics["profit_factor"] = round(sum(v for v in amounts if v > 0)/losses, 4) if losses else None
            report.metrics["closed_net_pnl"] = round(sum(amounts), 2)
        return result
