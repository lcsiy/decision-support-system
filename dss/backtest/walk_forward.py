"""Walk-forward 切分与参数选择。"""

from __future__ import annotations

import itertools
from typing import Any, Callable, Dict, Iterable, List, Sequence, Tuple


def split_dates(
    dates: Sequence[str],
    train_ratio: float = 0.6,
    validate_ratio: float = 0.2,
) -> Dict[str, List[str]]:
    ordered = sorted(str(d) for d in dates)
    n = len(ordered)
    train_end = int(n * train_ratio)
    validate_end = int(n * (train_ratio + validate_ratio))
    return {
        "train": ordered[:train_end],
        "validate": ordered[train_end:validate_end],
        "test": ordered[validate_end:],
    }


def parameter_grid(params: Dict[str, Iterable[Any]]) -> List[Dict[str, Any]]:
    keys = list(params)
    return [dict(zip(keys, values)) for values in itertools.product(*(params[k] for k in keys))]


def walk_forward_select(
    dates: Sequence[str],
    params: Dict[str, Iterable[Any]],
    train_fn: Callable[[List[str], Dict[str, Any]], float],
    validate_fn: Callable[[List[str], Dict[str, Any]], float],
    train_ratio: float = 0.6,
    validate_ratio: float = 0.2,
) -> Dict[str, Any]:
    """只用 train 选参，validate 只报告；验证集不参与调参。"""
    splits = split_dates(dates, train_ratio, validate_ratio)
    results = []
    for param in parameter_grid(params):
        train_score = float(train_fn(splits["train"], param))
        results.append({"param": param, "train_score": train_score})

    best = max(results, key=lambda r: r["train_score"]) if results else None
    if best is None:
        return {"best": None, "results": [], "splits": splits, "validate_score": None}
    validate_score = float(validate_fn(splits["validate"], best["param"]))
    return {
        "best": best,
        "results": results,
        "splits": splits,
        "validate_score": validate_score,
    }
