"""回测统计校正：DSR、PBO、family-wise、2x 成本压力。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Sequence, Tuple

import numpy as np


def sharpe_ratio(pnls: Sequence[float]) -> float:
    values = np.asarray([float(x) for x in pnls], dtype=float)
    if len(values) < 2 or values.std(ddof=1) == 0:
        return 0.0
    return float(values.mean() / values.std(ddof=1) * math.sqrt(len(values)))


def deflated_sharpe_ratio(
    sharpe: float,
    n: int,
    trials: int,
    skew: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Bailey/López de Prado 近似：多重试验后的 DSR。"""
    if n < 2 or trials < 1:
        return 0.0
    if trials == 1:
        expected_max = 0.0
    else:
        expected_max = math.sqrt(2 * math.log(max(2, trials)))
    denom = math.sqrt(max(1e-9, 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe ** 2))
    z = (sharpe - expected_max) * math.sqrt(n - 1) / denom
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def probability_of_backtest_overfitting(
    performance_matrix: Sequence[Sequence[float]],
    n_splits: int = 8,
) -> float | None:
    """简化 CSCV：按列切分 IS/OS，统计 IS 最优在 OS 落到后 50% 的比例。"""
    matrix = np.asarray(performance_matrix, dtype=float)
    if matrix.ndim != 2 or matrix.shape[0] < 2 or matrix.shape[1] < 4:
        return None
    if n_splits < 2 or not np.isfinite(matrix).all():
        return None
    n_configs, n_periods = matrix.shape
    cuts = np.array_split(np.arange(n_periods), min(n_splits, n_periods))
    overfit = total = 0
    for split in cuts:
        mask = np.ones(n_periods, dtype=bool)
        mask[split] = False
        if not mask.any():
            continue
        is_perf = matrix[:, mask].mean(axis=1)
        os_perf = matrix[:, split].mean(axis=1)
        best = int(np.argmax(is_perf))
        rank = (os_perf <= os_perf[best]).mean()
        overfit += int(rank <= 0.5)
        total += 1
    return overfit / total if total else 0.0


def two_x_cost_stress(pnls: Iterable[float], extra_cost_pct: float = 0.2) -> List[float]:
    return [float(x) - abs(float(extra_cost_pct)) for x in pnls]


def family_wise_bonferroni(p_values: Iterable[float], alpha: float = 0.05) -> List[Tuple[float, bool]]:
    pvals = list(float(x) for x in p_values)
    if not pvals:
        return []
    threshold = alpha / len(pvals)
    return [(p, p <= threshold) for p in pvals]


@dataclass
class TrialRecord:
    name: str
    params: dict
    sharpe: float
    p_value: float
    train_metrics: dict = field(default_factory=dict)
    test_metrics: dict = field(default_factory=dict)
    dsr: float | None = None
    pbo: float | None = None
    mfe_pct: float = 0.0
    mae_pct: float = 0.0
    conclusion: str = ""


@dataclass
class TrialRegistry:
    trials: List[TrialRecord] = field(default_factory=list)

    def add(
        self,
        name: str,
        params: dict,
        sharpe: float,
        p_value: float,
        **kwargs: Any,
    ) -> None:
        allowed = {
            "train_metrics", "test_metrics", "dsr", "pbo",
            "mfe_pct", "mae_pct", "conclusion",
        }
        extra = {k: v for k, v in kwargs.items() if k in allowed}
        self.trials.append(TrialRecord(
            name=name, params=dict(params), sharpe=float(sharpe),
            p_value=float(p_value), **extra,
        ))

    @property
    def count(self) -> int:
        return len(self.trials)

    def adjusted_significance(self, alpha: float = 0.05):
        adjusted = family_wise_bonferroni([t.p_value for t in self.trials], alpha)
        return [
            {"name": t.name, "sharpe": t.sharpe, "p_value": p, "significant": sig}
            for t, (p, sig) in zip(self.trials, adjusted)
        ]

    def report(self) -> dict:
        if not self.trials:
            return {"count": 0, "trials": []}
        return {
            "count": self.count,
            "trials": [
                {
                    "name": t.name, "params": t.params, "sharpe": t.sharpe,
                    "p_value": t.p_value, "train_metrics": t.train_metrics,
                    "test_metrics": t.test_metrics, "dsr": t.dsr, "pbo": t.pbo,
                    "mfe_pct": t.mfe_pct, "mae_pct": t.mae_pct,
                    "conclusion": t.conclusion,
                }
                for t in self.trials
            ],
            "family_wise": self.adjusted_significance(),
        }
