"""横截面因子标准化与排序。

把每只股票的原始 0-100 因子分转换为“在当前候选集中的分位”，
再按权重合成 `composite_cs`。排序只依赖候选集合与因子值，
不依赖数据接口返回顺序，也不受 LLM 判定影响。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence

DEFAULT_WEIGHTS = {
    "trend": 0.30,
    "momentum": 0.25,
    "volume": 0.20,
    "risk": 0.15,
    "market_env": 0.10,
}


def percentile_rank(values: Sequence[float]) -> List[float]:
    """0-100 分位；并列取平均名次。空输入返回空。"""
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [100.0]
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0
        score = avg_rank / (n - 1) * 100.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = score
        i = j + 1
    return ranks


def normalize_scores(
    rows: Iterable[dict],
    weights: Optional[Dict[str, float]] = None,
    factor_keys: Optional[Sequence[str]] = None,
) -> List[dict]:
    """为每行添加 `cs_<factor>` 与 `composite_cs`，并保留 `raw_composite_score`。"""
    rows = [dict(r) for r in rows]
    if not rows:
        return rows
    weights = dict(weights or DEFAULT_WEIGHTS)
    factor_keys = list(factor_keys or weights.keys())

    total_weight = sum(weights.get(k, 0.0) for k in factor_keys)
    if total_weight <= 0:
        raise ValueError("因子权重之和必须为正")

    for key in factor_keys:
        values = [float(r.get(key, 0) or 0) for r in rows]
        ranks = percentile_rank(values)
        for row, rank in zip(rows, ranks):
            row[f"cs_{key}"] = round(rank, 2)

    for row in rows:
        row["raw_composite_score"] = row.get("composite_score")
        composite = sum(
            row.get(f"cs_{key}", 0.0) * weights.get(key, 0.0)
            for key in factor_keys
        ) / total_weight
        row["composite_cs"] = round(composite, 2)
        # 对外展示与排序统一使用横截面分；原始分保留在 raw_composite_score
        row["composite_score"] = row["composite_cs"]
    return rows


def rank_candidates(rows: Iterable[dict], score_key: str = "composite_cs") -> List[dict]:
    """按横截面分降序；同分按 ts_code 升序，保证可复现。"""
    return sorted(
        rows,
        key=lambda r: (-float(r.get(score_key, 0) or 0), str(r.get("ts_code", ""))),
    )


def select_buy_candidates(
    rows: Iterable[dict],
    llm_enabled: bool,
    min_score: float = 60.0,
) -> List[dict]:
    """LLM 方向权限关闭时，按横截面分选股；开启时只认 LLM BUY。"""
    rows = list(rows)
    if llm_enabled:
        return [r for r in rows if str(r.get("llm_verdict", "")).upper() == "BUY"]
    return [
        r for r in rows
        if float(r.get("composite_cs", r.get("composite_score", 0)) or 0) >= min_score
    ]
