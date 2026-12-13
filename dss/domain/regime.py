"""Regime 快照与每策略 policy（纯规则，无 I/O）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Protocol, Tuple, runtime_checkable


@dataclass(frozen=True)
class RegimeSnapshot:
    as_of: str
    base_regime: str
    strategic_score: float
    tactical_score: float
    index_close: float
    ma5: float
    ma10: float
    ma20: float
    ma60: float
    ma120: float
    ma20_slope_pct: float
    breadth_today: float
    breadth_ema5: float
    breadth_ema10: float
    breadth_thrust: bool
    volatility_pct: float
    index_change_pct: float
    limit_up_count: int = 0
    limit_down_count: int = 0
    data_complete: bool = True
    reasons: Tuple[str, ...] = ()
    policy_version: str = "regime-v1"

    def input_hash_payload(self) -> Dict[str, object]:
        return {
            "as_of": self.as_of,
            "base_regime": self.base_regime,
            "index_close": round(self.index_close, 4),
            "ma5": round(self.ma5, 4),
            "ma10": round(self.ma10, 4),
            "ma20": round(self.ma20, 4),
            "ma60": round(self.ma60, 4),
            "ma120": round(self.ma120, 4),
            "ma20_slope_pct": round(self.ma20_slope_pct, 4),
            "breadth_today": round(self.breadth_today, 4),
            "breadth_ema5": round(self.breadth_ema5, 4),
            "breadth_ema10": round(self.breadth_ema10, 4),
            "breadth_thrust": self.breadth_thrust,
            "volatility_pct": round(self.volatility_pct, 4),
            "index_change_pct": round(self.index_change_pct, 4),
            "limit_up_count": self.limit_up_count,
            "limit_down_count": self.limit_down_count,
            "data_complete": self.data_complete,
        }


@dataclass(frozen=True)
class RegimeDecision:
    policy_name: str
    policy_version: str
    base_regime: str
    label: str
    allow_new: bool
    exposure_cap: float
    size_multiplier: float
    reasons: Tuple[str, ...] = ()
    snapshot: RegimeSnapshot | None = None

    def to_audit(self) -> Dict[str, object]:
        payload = {
            "policy_name": self.policy_name,
            "policy_version": self.policy_version,
            "base_regime": self.base_regime,
            "label": self.label,
            "allow_new": self.allow_new,
            "exposure_cap": self.exposure_cap,
            "size_multiplier": self.size_multiplier,
            "reasons": list(self.reasons),
        }
        if self.snapshot is not None:
            payload["inputs"] = self.snapshot.input_hash_payload()
        return payload


@runtime_checkable
class RegimePolicy(Protocol):
    name: str
    version: str

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        ...


class MomentumRegimePolicy:
    name = "momentum-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if not snapshot.data_complete:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "data_blocked",
                False, 0.0, 0.0, ("数据不完整，禁止新开仓",), snapshot,
            )
        regime = snapshot.base_regime
        if regime == "crisis":
            return RegimeDecision(
                self.name, self.version, regime, "crisis", False, 0.10, 0.0,
                ("crisis：禁止新开仓",), snapshot,
            )
        if snapshot.strategic_score < 40:
            # 例外只留给“downtrend + 单日极宽”的战术反弹，见下
            if regime not in ("downtrend",):
                return RegimeDecision(
                    self.name, self.version, regime, "strategic_low", False, 0.0, 0.0,
                    (f"战略分 {snapshot.strategic_score:.1f} < 40，禁止新开仓",), snapshot,
                )
        if regime == "uptrend":
            exposure, size = 0.80, 1.0
            if snapshot.strategic_score <= 60:
                exposure, size = 0.50, 0.50
            return RegimeDecision(
                self.name, self.version, regime, "uptrend", True, exposure, size,
                ("趋势确认：按战略分缩放仓位",), snapshot,
            )
        if regime == "range":
            exposure, size = 0.50, 0.75
            if snapshot.strategic_score <= 60:
                exposure, size = 0.50, 0.50
            return RegimeDecision(
                self.name, self.version, regime, "range", True, exposure, size,
                ("震荡：半仓以下",), snapshot,
            )

        # downtrend：只有宽度确认的反弹才允许小仓，不把单日宽度当趋势反转
        if snapshot.breadth_thrust:
            return RegimeDecision(
                self.name, self.version, regime, "rebound-thrust", True, 0.40, 0.50,
                (
                    "downtrend 下出现 10 日 EMA breadth thrust，允许半仓反弹",
                    f"breadth_ema10={snapshot.breadth_ema10:.3f}",
                ),
                snapshot,
            )
        if snapshot.breadth_today >= 0.80:
            return RegimeDecision(
                self.name, self.version, regime, "rebound-tactical", True, 0.20, 0.25,
                (
                    "downtrend 下单日宽度>=80%，仅允许 1/4 战术反弹仓，不追高",
                    f"breadth_today={snapshot.breadth_today:.3f}",
                ),
                snapshot,
            )
        return RegimeDecision(
            self.name, self.version, regime, "downtrend", False, 0.20, 0.0,
            ("downtrend 且无反弹确认：禁止新开仓",), snapshot,
        )


class UptrendMomentumPolicy:
    """实验：只在 uptrend 且战略分>=60 时允许动量仓。"""

    name = "uptrend-momentum-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if not snapshot.data_complete:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "data_blocked",
                False, 0.0, 0.0, ("数据不完整，禁止新开仓",), snapshot,
            )
        if snapshot.base_regime != "uptrend":
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "not_uptrend",
                False, 0.0, 0.0, ("只在 uptrend 允许动量仓",), snapshot,
            )
        if snapshot.strategic_score < 60:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "strategic_low",
                False, 0.0, 0.0,
                (f"战略分 {snapshot.strategic_score:.1f} < 60",), snapshot,
            )
        return RegimeDecision(
            self.name, self.version, snapshot.base_regime, "uptrend", True, 0.80, 1.0,
            ("uptrend + 战略分>=60：允许动量仓",), snapshot,
        )


class ReversalRegimePolicy:
    """低流动性反转：downtrend/crisis 禁止，range 半仓，uptrend 正常。"""

    name = "reversal-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if not snapshot.data_complete:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "data_blocked",
                False, 0.0, 0.0, ("数据不完整，禁止新开仓",), snapshot,
            )
        if snapshot.base_regime in ("crisis", "downtrend"):
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "risk_off",
                False, 0.0, 0.0, ("downtrend/crisis 禁止接飞刀",), snapshot,
            )
        if snapshot.base_regime == "range":
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "range", True, 0.50, 0.50,
                ("range：半仓反转",), snapshot,
            )
        return RegimeDecision(
            self.name, self.version, snapshot.base_regime, "uptrend", True, 0.80, 1.0,
            ("uptrend：正常反转仓",), snapshot,
        )


class OversoldRegimePolicy:
    name = "oversold-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if not snapshot.data_complete:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "data_blocked",
                False, 0.0, 0.0, ("数据不完整，禁止新开仓",), snapshot,
            )
        if snapshot.base_regime == "crisis":
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "crisis", False, 0.0, 0.0,
                ("crisis/跌停链：禁止抄底",), snapshot,
            )
        if snapshot.base_regime == "uptrend" and snapshot.index_change_pct <= -2.0:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "uptrend-sharp-drop",
                True, 0.20, 0.25, ("上升趋势中的急跌：1/4 战术仓",), snapshot,
            )
        if snapshot.base_regime in ("downtrend", "range"):
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "weak-market", True, 0.25, 0.25,
                ("弱市/震荡：仅 1/4 超跌仓",), snapshot,
            )
        return RegimeDecision(
            self.name, self.version, snapshot.base_regime, "no-edge", False, 0.0, 0.0,
            ("无超跌优势",), snapshot,
        )


class MediumTermRegimePolicy:
    name = "medium-term-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if not snapshot.data_complete:
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "data_blocked",
                False, 0.0, 0.0, ("数据不完整，禁止新开仓",), snapshot,
            )
        if snapshot.base_regime in ("crisis", "downtrend"):
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "risk-off", False, 0.0, 0.0,
                ("中长线在危机/下跌趋势不新开仓",), snapshot,
            )
        if snapshot.base_regime == "range":
            return RegimeDecision(
                self.name, self.version, snapshot.base_regime, "range", True, 0.30, 0.50,
                ("震荡：三成仓",), snapshot,
            )
        return RegimeDecision(
            self.name, self.version, snapshot.base_regime, "uptrend", True, 0.60, 1.0,
            ("趋势：六成仓",), snapshot,
        )


def replay(policy: RegimePolicy, snapshot: RegimeSnapshot) -> RegimeDecision:
    return policy.evaluate(snapshot)


class RotationRegimePolicy:
    """弱市收紧策略总市值，避免逐单减半后最低佣金占比过高。"""

    name = "rotation-v1"
    version = "1.0.0"

    def evaluate(self, snapshot: RegimeSnapshot) -> RegimeDecision:
        if (not snapshot.data_complete or snapshot.base_regime not in {"uptrend", "range", "downtrend"}
                or snapshot.breadth_today < 0.10 or snapshot.index_change_pct <= -3):
            return RegimeDecision(self.name, self.version, snapshot.base_regime, "risk_off",
                                  False, 0, 0, ("行情缺失或市场急跌",), snapshot)
        cap = 0.55 if snapshot.base_regime == "downtrend" else 0.90
        return RegimeDecision(self.name, self.version, snapshot.base_regime, snapshot.base_regime,
                              True, cap, 1.0, ("按市场状态限制策略总市值",), snapshot)
