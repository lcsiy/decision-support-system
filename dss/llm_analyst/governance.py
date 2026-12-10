"""LLM 证据契约：没有真实 OHLCV/当前价/regime 时禁止输出 BUY/SELL。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import pandas as pd


class EvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class EvidenceBundle:
    ts_code: str
    ohlcv_df: Optional[pd.DataFrame]
    current_price: Optional[float]
    regime: Optional[str] = None
    position_cost: Optional[float] = None

    def missing(self) -> List[str]:
        missing = []
        if self.ohlcv_df is None or getattr(self.ohlcv_df, "empty", True):
            missing.append("ohlcv_df")
        elif len(self.ohlcv_df) < 10:
            missing.append("ohlcv_history<10")
        if self.current_price is None or float(self.current_price) <= 0:
            missing.append("current_price")
        if not self.regime:
            missing.append("regime")
        return missing


def require_evidence(bundle: EvidenceBundle) -> None:
    missing = bundle.missing()
    if missing:
        raise EvidenceError(f"LLM 证据不足: {', '.join(missing)}")


def validate_annotation(annotation: Dict[str, Any], bundle: EvidenceBundle) -> Dict[str, Any]:
    verdict = str(annotation.get("verdict", "")).upper()
    if verdict in ("BUY", "SELL"):
        require_evidence(bundle)
    return annotation
