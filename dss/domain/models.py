"""多策略平台的领域模型。

纯 Python dataclass；不得 import 数据适配器、数据库、LLM 或网络库。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple

_STRATEGY_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class Horizon(str, Enum):
    SHORT_1_2D = "short_1_2d"
    SHORT_1_5D = "short_1_5d"
    SHORT_1_10D = "short_1_10d"
    MEDIUM_1_2M = "medium_1_2m"


class SignalAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    REDUCE = "REDUCE"
    HOLD = "HOLD"


class PositionStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class StrategyMetadata:
    strategy_id: str
    name: str
    horizon: Horizon
    universe_policy: Dict[str, Any] = field(default_factory=dict)
    regime_policy: Dict[str, Any] = field(default_factory=dict)
    risk_profile: Dict[str, Any] = field(default_factory=dict)
    capital_weight: float = 0.0
    max_hold_days: int = 10
    benchmark: str = "000300.SH"
    version: str = "1.0.0"

    def __post_init__(self):
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 必须是 kebab-case: {self.strategy_id!r}")
        if not self.name.strip():
            raise ValueError("name 不能为空")
        if not isinstance(self.horizon, Horizon):
            raise ValueError("horizon 必须是 Horizon")
        for field_name in ("universe_policy", "regime_policy", "risk_profile"):
            if not isinstance(getattr(self, field_name), dict):
                raise ValueError(f"{field_name} 必须是 dict")
        if not 0 <= float(self.capital_weight) <= 1:
            raise ValueError("capital_weight 必须在 0-1")
        if int(self.max_hold_days) < 1:
            raise ValueError("max_hold_days 必须 >=1")
        risk = self.risk_profile
        risk_pct = risk.get("risk_per_trade_pct")
        if risk_pct is not None and not 0 < float(risk_pct) <= 0.05:
            raise ValueError("risk_per_trade_pct 必须在 (0, 0.05]")
        if not str(self.benchmark).strip():
            raise ValueError("benchmark 不能为空")
        if not self.version.strip() or any(ch.isspace() for ch in self.version):
            raise ValueError("version 不能为空且不能含空白")


@dataclass(frozen=True)
class Bar:
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    amount: float = 0.0
    pct_chg: float = 0.0
    source: str = "daily"
    adjustment: str = "none"
    as_of: str = ""
    is_synthetic: bool = False
    ts_code: str = ""


@dataclass(frozen=True)
class MarketSnapshot:
    as_of: str
    trade_date: str
    source: str
    adjustment: str
    is_intraday: bool
    bars: Tuple[Bar, ...] = ()
    index_state: Dict[str, Any] = field(default_factory=dict)
    breadth: Dict[str, Any] = field(default_factory=dict)
    features: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def latest(self) -> Bar:
        if not self.bars:
            raise ValueError("snapshot 为空")
        return self.bars[-1]

    @property
    def has_synthetic_today(self) -> bool:
        return bool(self.bars and self.bars[-1].is_synthetic and self.bars[-1].trade_date == self.trade_date)


@dataclass(frozen=True)
class Signal:
    strategy_id: str
    ts_code: str
    action: SignalAction
    as_of: str
    confidence: float = 0.0
    entry_price: Optional[float] = None
    stop_price: Optional[float] = None
    target_price: Optional[float] = None
    horizon: Optional[Horizon] = None
    sleeve_id: str = ""
    reason: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 非法: {self.strategy_id!r}")
        if not 0 <= float(self.confidence) <= 1:
            raise ValueError("confidence 必须在 0-1")
        if not isinstance(self.action, SignalAction):
            raise ValueError("action 必须是 SignalAction")
        if self.horizon is not None and not isinstance(self.horizon, Horizon):
            raise ValueError("horizon 必须是 Horizon")


@dataclass(frozen=True)
class StrategyReview:
    """策略对已有仓位的复核结论；与买入 Signal 分离，避免重复开仓。"""

    strategy_id: str
    ts_code: str
    as_of: str
    action: SignalAction = SignalAction.HOLD
    reason: str = ""
    exit_price: Optional[float] = None
    urgency: str = "normal"
    evidence: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 非法: {self.strategy_id!r}")
        if not isinstance(self.action, SignalAction):
            raise ValueError("action 必须是 SignalAction")
        if self.urgency not in ("normal", "high"):
            raise ValueError("urgency 必须是 normal/high")


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    strategy_id: str
    sleeve_id: str
    ts_code: str
    side: str
    qty: int
    price: float
    as_of: str
    reason: str = ""
    idempotency_key: str = ""

    def __post_init__(self):
        if self.side not in ("buy", "sell"):
            raise ValueError("side 必须是 buy/sell")
        if int(self.qty) <= 0:
            raise ValueError("qty 必须 >0")
        if float(self.price) <= 0:
            raise ValueError("price 必须 >0")
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 非法: {self.strategy_id!r}")


@dataclass(frozen=True)
class Position:
    position_id: str
    strategy_id: str
    sleeve_id: str
    ts_code: str
    qty: int
    entry_price: float
    entry_date: str
    stop_price: Optional[float] = None
    highest_price: Optional[float] = None
    status: PositionStatus = PositionStatus.OPEN
    exit_date: Optional[str] = None
    exit_price: Optional[float] = None


@dataclass(frozen=True)
class Sleeve:
    sleeve_id: str
    strategy_id: str
    capital_weight: float
    nav: float
    cash: float
    risk_budget_pct: float
    max_positions: int = 3

    def __post_init__(self):
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 非法: {self.strategy_id!r}")
        if not 0 <= float(self.capital_weight) <= 1:
            raise ValueError("capital_weight 必须在 0-1")
        if not 0 < float(self.risk_budget_pct) <= 0.05:
            raise ValueError("risk_budget_pct 必须在 (0, 0.05]")
        if int(self.max_positions) < 1:
            raise ValueError("max_positions 必须 >=1")


@dataclass(frozen=True)
class Trade:
    trade_id: str
    position_id: str
    strategy_id: str
    sleeve_id: str
    ts_code: str
    side: str
    price: float
    qty: int
    trade_date: str
    fees: float = 0.0
    slippage: float = 0.0

    def __post_init__(self):
        if self.side not in ("buy", "sell"):
            raise ValueError("side 必须是 buy/sell")
        if int(self.qty) <= 0 or float(self.price) <= 0:
            raise ValueError("qty/price 必须 >0")
        if not _STRATEGY_ID.match(self.strategy_id):
            raise ValueError(f"strategy_id 非法: {self.strategy_id!r}")
