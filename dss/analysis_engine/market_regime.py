"""市场 regime 状态机。

四档：uptrend / range / downtrend / crisis。
每档映射 allow_new、max_gross_exposure、max_positions、stop_tightening。
数据不完整/缺失一律按 crisis（fail-closed），不允许新开仓。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class RegimeInputs:
    index_close: Optional[float] = None
    ma20: Optional[float] = None
    ma60: Optional[float] = None
    ma20_slope_pct: Optional[float] = None   # 近 5 日 MA20 斜率（%）
    breadth_up_ratio: Optional[float] = None  # 上涨家数占比 0-1
    volatility_pct: Optional[float] = None    # 日波动率/ATR%（%）
    index_change_pct: Optional[float] = None  # 当日指数涨跌幅（%）
    as_of: str = ""
    data_source: str = ""

    def missing(self) -> list:
        required = {
            "index_close": self.index_close,
            "ma20": self.ma20,
            "ma60": self.ma60,
            "ma20_slope_pct": self.ma20_slope_pct,
            "breadth_up_ratio": self.breadth_up_ratio,
            "volatility_pct": self.volatility_pct,
        }
        missing = []
        for key, value in required.items():
            if value is None or (isinstance(value, float) and not np.isfinite(value)):
                missing.append(key)
        return missing


@dataclass(frozen=True)
class RegimeResult:
    regime: str
    allow_new: bool
    max_gross_exposure: float
    max_positions: int
    stop_tightening: bool
    reasons: list = field(default_factory=list)
    inputs: Dict[str, Any] = field(default_factory=dict)
    data_complete: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "regime": self.regime,
            "allow_new": self.allow_new,
            "max_gross_exposure": self.max_gross_exposure,
            "max_positions": self.max_positions,
            "stop_tightening": self.stop_tightening,
            "reasons": self.reasons,
            "inputs": self.inputs,
            "data_complete": self.data_complete,
        }


def breadth_from_daily(df: pd.DataFrame) -> Optional[float]:
    """从全市场日线计算上涨家数占比；数据不足返回 None（fail-closed）。"""
    if df is None or df.empty or "pct_chg" not in df.columns:
        return None
    values = pd.to_numeric(df["pct_chg"], errors="coerce").dropna()
    if len(values) < 100:
        return None
    return float((values > 0).mean())


def breadth_from_quotes(
    quotes: Dict[str, Dict],
    min_coverage: int = 1000,
) -> Dict:
    """从全市场实时报价计算当日宽度。

    返回 ``{'up_ratio': float|None, 'coverage': int, 'source': 'realtime', 'error': str}``。
    覆盖不足或价格/昨收缺失时 up_ratio=None，调用方必须 fail-closed，不得回退 T-1。
    """
    if not quotes:
        return {"up_ratio": None, "coverage": 0, "source": "realtime", "error": "empty_quotes"}

    up = 0
    total = 0
    for quote in quotes.values():
        if not isinstance(quote, dict):
            continue
        price = quote.get("price", quote.get("current", quote.get("close", quote.get("last"))))
        pre_close = quote.get("pre_close", quote.get("preclose", quote.get("yesterday_close")))
        try:
            price_f = float(price)
            pre_f = float(pre_close)
        except (TypeError, ValueError):
            continue
        if price_f <= 0 or pre_f <= 0:
            continue
        total += 1
        if price_f > pre_f:
            up += 1

    if total < min_coverage:
        return {
            "up_ratio": None,
            "coverage": total,
            "source": "realtime",
            "error": f"coverage<{min_coverage}",
        }
    return {"up_ratio": up / total, "coverage": total, "source": "realtime", "error": ""}


def new_position_gate(
    regime: RegimeResult,
    market_score: Optional[float],
    min_market_score: float = 50.0,
) -> tuple:
    """regime + 市场评分双重闸门。返回 (allow, reasons)。"""
    reasons = []
    if not regime.allow_new:
        reasons.append(f"regime={regime.regime} 禁止新开仓")
    if market_score is None:
        reasons.append("市场评分缺失，禁止新开仓")
    elif market_score < min_market_score:
        reasons.append(f"市场评分 {market_score:.1f} < 阈值 {min_market_score:.1f}")
    return (len(reasons) == 0), reasons


class MarketRegimeClassifier:
    """确定性 regime 分类器；阈值可通过构造参数覆盖。"""

    def __init__(
        self,
        slope_down_pct: float = -0.5,
        slope_up_pct: float = 0.5,
        breadth_weak: float = 0.40,
        breadth_strong: float = 0.55,
        vol_high_pct: float = 3.5,
        crisis_change_pct: float = -3.0,
    ):
        self.slope_down_pct = slope_down_pct
        self.slope_up_pct = slope_up_pct
        self.breadth_weak = breadth_weak
        self.breadth_strong = breadth_strong
        self.vol_high_pct = vol_high_pct
        self.crisis_change_pct = crisis_change_pct

    def classify(self, inputs: RegimeInputs) -> RegimeResult:
        missing = inputs.missing()
        if missing:
            return RegimeResult(
                regime="crisis",
                allow_new=False,
                max_gross_exposure=0.10,
                max_positions=1,
                stop_tightening=True,
                reasons=[f"数据缺失，按 crisis 处理: {', '.join(missing)}"],
                inputs=inputs.__dict__,
                data_complete=False,
            )

        close = float(inputs.index_close)
        ma20 = float(inputs.ma20)
        ma60 = float(inputs.ma60)
        slope = float(inputs.ma20_slope_pct)
        breadth = float(inputs.breadth_up_ratio)
        vol = float(inputs.volatility_pct)
        change = float(inputs.index_change_pct or 0.0)

        below_ma20 = close < ma20
        below_ma60 = close < ma60
        ma20_down = slope <= self.slope_down_pct
        ma20_up = slope >= self.slope_up_pct
        breadth_weak = breadth < self.breadth_weak
        breadth_strong = breadth >= self.breadth_strong
        vol_high = vol >= self.vol_high_pct

        reasons = [
            f"close={close:.2f} ma20={ma20:.2f} ma60={ma60:.2f}",
            f"ma20_slope={slope:.2f}% breadth={breadth:.2f} vol={vol:.2f}% change={change:.2f}%",
        ]

        crisis = (
            change <= self.crisis_change_pct
            or (below_ma20 and below_ma60 and breadth_weak and (vol_high or slope <= -2.0))
        )
        if crisis:
            reasons.append("危机条件：急跌或跌破 MA20/MA60 且宽度弱、波动高")
            return RegimeResult(
                regime="crisis", allow_new=False, max_gross_exposure=0.10,
                max_positions=1, stop_tightening=True, reasons=reasons,
                inputs=inputs.__dict__,
            )

        if below_ma20 and (ma20_down or breadth_weak):
            reasons.append("弱势条件：跌破 MA20 且 MA20 下行或宽度弱")
            return RegimeResult(
                regime="downtrend", allow_new=False, max_gross_exposure=0.20,
                max_positions=1, stop_tightening=True, reasons=reasons,
                inputs=inputs.__dict__,
            )

        if below_ma60 and ma20_down:
            reasons.append("弱势条件：跌破 MA60 且 MA20 下行")
            return RegimeResult(
                regime="downtrend", allow_new=False, max_gross_exposure=0.20,
                max_positions=1, stop_tightening=True, reasons=reasons,
                inputs=inputs.__dict__,
            )

        if (not below_ma20) and (not below_ma60) and ma20_up and breadth_strong:
            reasons.append("强势条件：站上 MA20/MA60、MA20 上行、宽度强")
            return RegimeResult(
                regime="uptrend", allow_new=True, max_gross_exposure=0.80,
                max_positions=3, stop_tightening=False, reasons=reasons,
                inputs=inputs.__dict__,
            )

        reasons.append("震荡条件：未满足强弱趋势的确认")
        return RegimeResult(
            regime="range", allow_new=True, max_gross_exposure=0.50,
            max_positions=3, stop_tightening=False, reasons=reasons,
            inputs=inputs.__dict__,
        )

    def classify_from_series(
        self,
        index_df: pd.DataFrame,
        breadth_up_ratio: Optional[float] = None,
        volatility_pct: Optional[float] = None,
        as_of: str = "",
        data_source: str = "",
    ) -> RegimeResult:
        """从指数日线 Series 计算 MA20/MA60/斜率/当日涨跌，再分类。"""
        if index_df is None or index_df.empty or "close" not in index_df.columns:
            return self.classify(RegimeInputs(as_of=as_of, data_source=data_source))
        df = index_df.sort_values("trade_date").reset_index(drop=True) if "trade_date" in index_df.columns else index_df.reset_index(drop=True)
        close = pd.to_numeric(df["close"], errors="coerce")
        if close.notna().sum() < 60:
            return self.classify(RegimeInputs(as_of=as_of, data_source=data_source))
        ma20 = close.rolling(20).mean()
        ma60 = close.rolling(60).mean()
        slope = (ma20.iloc[-1] / ma20.iloc[-6] - 1) * 100 if len(ma20) >= 6 else None
        change = (close.iloc[-1] / close.iloc[-2] - 1) * 100 if len(close) >= 2 else None
        return self.classify(RegimeInputs(
            index_close=float(close.iloc[-1]),
            ma20=float(ma20.iloc[-1]),
            ma60=float(ma60.iloc[-1]),
            ma20_slope_pct=float(slope) if slope is not None else None,
            breadth_up_ratio=breadth_up_ratio,
            volatility_pct=volatility_pct,
            index_change_pct=float(change) if change is not None else None,
            as_of=as_of,
            data_source=data_source,
        ))
