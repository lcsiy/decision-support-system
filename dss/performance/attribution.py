"""交易归因：按月份、个股、评分、持有期分组。"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List


def _group(trades: Iterable[dict], key_fn: Callable[[dict], str]) -> Dict[str, Any]:
    groups: Dict[str, List[float]] = {}
    for t in trades:
        pnl = t.get("pnl_pct")
        if pnl is None:
            continue
        groups.setdefault(key_fn(t), []).append(float(pnl))
    return {
        key: {
            "count": len(values),
            "sum_pnl_pct": round(sum(values), 2),
            "avg_pnl_pct": round(sum(values) / len(values), 3),
            "wins": sum(1 for x in values if x > 0),
        }
        for key, values in sorted(groups.items())
    }


def attribution_by_month(trades: Iterable[dict]) -> Dict[str, Any]:
    return _group(trades, lambda t: str(t.get("sell_date") or t.get("exit_date") or "")[:6] or "unknown")


def attribution_by_stock(trades: Iterable[dict]) -> Dict[str, Any]:
    return _group(trades, lambda t: str(t.get("ts_code") or "unknown"))


def attribution_by_score(trades: Iterable[dict]) -> Dict[str, Any]:
    def bucket(t):
        score = t.get("buy_composite_score")
        if not score:
            return "unknown"
        score = float(score)
        if score >= 95:
            return "95-100"
        if score >= 90:
            return "90-95"
        if score >= 80:
            return "80-90"
        return "<80"
    return _group(trades, bucket)


def attribution_by_strategy(trades: Iterable[dict]) -> Dict[str, Any]:
    return _group(trades, lambda t: str(t.get("strategy_id") or "swing-legacy"))


def attribution_by_sleeve(trades: Iterable[dict]) -> Dict[str, Any]:
    return _group(trades, lambda t: str(t.get("sleeve_id") or "swing-legacy"))


def cost_breakdown(trades: Iterable[dict]) -> Dict[str, Any]:
    fees = slippage = 0.0
    for trade in trades:
        fees += float(trade.get("fees", 0) or 0)
        slippage += float(trade.get("slippage", 0) or 0)
    return {"fees": round(fees, 2), "slippage": round(slippage, 2), "total": round(fees + slippage, 2)}


def attribution_by_hold_days(trades: Iterable[dict]) -> Dict[str, Any]:
    def bucket(t):
        days = t.get("hold_days")
        if days is None:
            return "unknown"
        days = int(days)
        if days <= 1:
            return "0-1"
        if days <= 3:
            return "2-3"
        if days <= 7:
            return "4-7"
        return "8+"
    return _group(trades, bucket)
