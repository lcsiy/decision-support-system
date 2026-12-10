"""LLM A/B 增量价值比较。"""

from __future__ import annotations

from typing import Dict


def compare_llm_value(
    baseline: Dict[str, float],
    with_llm: Dict[str, float],
    min_expectancy_gain: float = 0.0,
    min_trades: int = 30,
) -> Dict:
    keys = ("avg_pnl_pct", "win_rate", "max_drawdown_pct", "count")
    deltas = {}
    for key in keys:
        deltas[key] = round(float(with_llm.get(key, 0) or 0) - float(baseline.get(key, 0) or 0), 3)

    count = int(with_llm.get("count", 0) or 0)
    has_value = (
        count >= min_trades
        and deltas["avg_pnl_pct"] > min_expectancy_gain
    )
    return {
        "deltas": deltas,
        "has_incremental_value": has_value,
        "reason": (
            "LLM 在样本外提高期望，可保留方向权限"
            if has_value else
            "LLM 未证明增量价值，默认关闭方向权限，仅保留新闻/风险标注"
        ),
    }
