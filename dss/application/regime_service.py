"""Regime 服务：从本地指数/宽度数据构造快照，再交给每策略 policy。"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from dss.analysis_engine.market_regime import (
    MarketRegimeClassifier,
    RegimeInputs,
)
from dss.data_layer.breadth import ema, is_breadth_thrust
from dss.data_layer.data_status import DataUnavailable
from dss.domain.models import StrategyMetadata
from dss.domain.regime import RegimeDecision, RegimePolicy, RegimeSnapshot


def load_breadth_series(
    warehouse: Any,
    end_date: str,
    lookback: int = 750,
) -> List[float]:
    """从本地 breadth 表读取历史宽度；禁止未来数据。"""
    try:
        df = warehouse.read_df("breadth", "trade_date <= ?", (_ymd(end_date),))
    except Exception as exc:  # noqa: BLE001
        raise DataUnavailable("breadth", f"warehouse breadth unavailable: {exc}") from exc
    if df is None or df.empty or "up_ratio" not in df.columns:
        raise DataUnavailable("breadth", "warehouse breadth empty")
    df = df.sort_values("trade_date").tail(int(lookback))
    values = [float(x) for x in pd.to_numeric(df["up_ratio"], errors="coerce").dropna()]
    if len(values) < 30:
        raise DataUnavailable("breadth", f"breadth history too short: {len(values)}")
    return values


def _ymd(value: Any) -> str:
    text = str(value or "").strip()
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else text


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if np.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def build_regime_snapshot(
    index_df: pd.DataFrame,
    breadth_series: Sequence[float],
    breadth_today: Optional[float],
    *,
    as_of: str,
    limit_up_count: int = 0,
    limit_down_count: int = 0,
    classifier: Optional[MarketRegimeClassifier] = None,
) -> RegimeSnapshot:
    if index_df is None or index_df.empty or "close" not in index_df.columns:
        return RegimeSnapshot(
            as_of=as_of, base_regime="crisis", strategic_score=0, tactical_score=0,
            index_close=0, ma5=0, ma10=0, ma20=0, ma60=0, ma120=0,
            ma20_slope_pct=0, breadth_today=_safe_float(breadth_today),
            breadth_ema5=0, breadth_ema10=0, breadth_thrust=False, volatility_pct=0,
            index_change_pct=0, limit_up_count=limit_up_count,
            limit_down_count=limit_down_count, data_complete=False,
            reasons=("指数日线为空",),
        )

    df = index_df.copy()
    if "trade_date" in df.columns:
        df["trade_date"] = df["trade_date"].astype(str).map(_ymd)
        as_of_ymd = _ymd(as_of)
        if (df["trade_date"] > as_of_ymd).any():
            raise DataUnavailable("index_daily", f"index data contains future rows > {as_of}")
        df = df.sort_values("trade_date")
    close = pd.to_numeric(df["close"], errors="coerce").dropna().reset_index(drop=True)
    if len(close) < 60:
        return RegimeSnapshot(
            as_of=as_of, base_regime="crisis", strategic_score=0, tactical_score=0,
            index_close=float(close.iloc[-1]) if len(close) else 0,
            ma5=0, ma10=0, ma20=0, ma60=0, ma120=0,
            ma20_slope_pct=0, breadth_today=_safe_float(breadth_today),
            breadth_ema5=0, breadth_ema10=0, breadth_thrust=False, volatility_pct=0,
            index_change_pct=0, limit_up_count=limit_up_count,
            limit_down_count=limit_down_count, data_complete=False,
            reasons=(f"指数历史不足 60 日: {len(close)}",),
        )

    ma5 = close.rolling(5).mean().iloc[-1]
    ma10 = close.rolling(10).mean().iloc[-1]
    ma20_series = close.rolling(20).mean()
    ma20 = ma20_series.iloc[-1]
    ma60 = close.rolling(60).mean().iloc[-1]
    ma120 = close.rolling(120).mean().iloc[-1] if len(close) >= 120 else ma60
    slope = (ma20 / ma20_series.iloc[-6] - 1) * 100 if len(ma20_series) >= 6 else 0.0
    change = (close.iloc[-1] / close.iloc[-2] - 1) * 100 if len(close) >= 2 else 0.0
    returns = close.pct_change().dropna() * 100
    volatility = float(returns.tail(20).std()) if len(returns) else 0.0

    series = [float(x) for x in breadth_series if x is not None]
    breadth_today_value = _safe_float(breadth_today, -1.0)
    complete = breadth_today is not None and 0 <= breadth_today_value <= 1
    if complete:
        series_for_ema = series + [breadth_today_value]
    else:
        series_for_ema = series
    ema5 = float(ema(series_for_ema, span=5).iloc[-1]) if series_for_ema else 0.0
    ema10 = float(ema(series_for_ema, span=10).iloc[-1]) if series_for_ema else 0.0
    thrust = is_breadth_thrust(series_for_ema) if series_for_ema else False

    classifier = classifier or MarketRegimeClassifier()
    result = classifier.classify(RegimeInputs(
        index_close=float(close.iloc[-1]),
        ma20=float(ma20),
        ma60=float(ma60),
        ma20_slope_pct=float(slope),
        breadth_up_ratio=breadth_today_value if complete else None,
        volatility_pct=volatility,
        index_change_pct=float(change),
        as_of=as_of,
        data_source="warehouse",
    ))

    strategic = 0.0
    strategic += 30 if close.iloc[-1] > ma60 else 0
    strategic += 20 if ma20 > ma60 else 0
    strategic += 20 if complete and breadth_today_value > 0.45 else 0
    strategic += 15 if volatility < 3.5 else 0
    strategic += 15 if (
        limit_down_count > 0 and limit_up_count > 1.5 * limit_down_count
    ) else 0

    tactical = 0.0
    if complete:
        tactical += breadth_today_value * 60
    tactical += max(0.0, min(20.0, (float(change) + 3) / 6 * 20))
    tactical += 10 if ma5 > ma10 else 0
    tactical += 10 if close.iloc[-1] > ma5 else 0

    reasons = list(result.reasons)
    reasons.append(f"breadth_today={breadth_today_value:.3f} ema10={ema10:.3f} thrust={thrust}")

    return RegimeSnapshot(
        as_of=as_of,
        base_regime=result.regime,
        strategic_score=round(strategic, 2),
        tactical_score=round(tactical, 2),
        index_close=float(close.iloc[-1]),
        ma5=float(ma5), ma10=float(ma10), ma20=float(ma20),
        ma60=float(ma60), ma120=float(ma120),
        ma20_slope_pct=float(slope),
        breadth_today=breadth_today_value if complete else 0.0,
        breadth_ema5=ema5,
        breadth_ema10=ema10,
        breadth_thrust=thrust,
        volatility_pct=float(volatility),
        index_change_pct=float(change),
        limit_up_count=int(limit_up_count),
        limit_down_count=int(limit_down_count),
        data_complete=bool(result.data_complete and complete),
        reasons=tuple(reasons),
    )


def evaluate_policy(
    policy: RegimePolicy,
    snapshot: RegimeSnapshot,
) -> RegimeDecision:
    return policy.evaluate(snapshot)


def policy_for_metadata(
    metadata: StrategyMetadata,
    policies: Mapping[str, RegimePolicy],
) -> RegimePolicy:
    name = str((metadata.regime_policy or {}).get("policy", "")).strip()
    if not name:
        raise ValueError(f"{metadata.strategy_id} 未声明 regime_policy.policy")
    if name not in policies:
        raise ValueError(f"{metadata.strategy_id} 引用了未知 regime policy: {name}")
    return policies[name]


def strategy_decisions(registry, state):
    """日常与历史快照共用相同的策略环境规则。"""
    from types import SimpleNamespace

    class CompatibilitySnapshot(SimpleNamespace):
        def input_hash_payload(self):
            return dict(vars(self), source="legacy")

    from dss.domain.regime import (
        MediumTermRegimePolicy, MomentumRegimePolicy, OversoldRegimePolicy,
        ReversalRegimePolicy, RotationRegimePolicy, UptrendMomentumPolicy,
    )
    policies = {cls.name: cls() for cls in (
        MediumTermRegimePolicy, MomentumRegimePolicy, OversoldRegimePolicy,
        ReversalRegimePolicy, RotationRegimePolicy, UptrendMomentumPolicy,
    )}
    snap = state.get("snapshot") or CompatibilitySnapshot(
        base_regime=state.get("regime", "crisis"),
        strategic_score=state.get("strategic_score", 0),
        data_complete=state.get("data_complete", False),
        breadth_thrust=state.get("breadth_thrust", False),
        breadth_today=state.get("breadth_today") or 0,
        index_change_pct=state.get("index_change_pct", 0),
        breadth_ema10=state.get("breadth_ema10", 0),
    )
    return {
        strategy.metadata.strategy_id: policy_for_metadata(strategy.metadata, policies).evaluate(snap)
        for strategy in registry.enabled() if strategy.metadata.regime_policy.get("policy")
    }
