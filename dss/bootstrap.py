"""平台装配：同一策略在 backtest/paper/shadow/off/live 间只替换 adapter。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from dss.adapters.sim_broker import SimBroker
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.adapters.system import SystemClock
from dss.adapters.tushare_market_data import TushareMarketDataAdapter
from dss.adapters.warehouse_market_data import WarehouseMarketDataAdapter
from dss.application.order_service import OrderService
from dss.application.use_cases import AllocateCapital, RunDailyCycle
from dss.config import Config
from dss.data_layer.batch_client import TushareBatchClient
from dss.data_layer.warehouse import Warehouse
from dss.domain.risk import RiskLimits, RiskManager
from dss.kernel.strategy_config import allocation_profile
from dss.kernel.events import EventBus
from dss.kernel.kernel import TradingKernel
from dss.kernel.registry import StrategyRegistry
from dss.ports.calendar import CalendarPort
from dss.ports.market_data import MarketDataPort
from dss.ports.notifier import NotifierPort

_VALID_MODES = ("backtest", "off", "shadow", "paper", "live")


@dataclass
class Platform:
    mode: str
    kernel: TradingKernel
    daily_cycle: RunDailyCycle
    market_data: MarketDataPort
    broker: Any
    ledger: Any
    warehouse: Optional[Warehouse] = None


def build_platform(
    mode: str,
    registry: StrategyRegistry,
    calendar: CalendarPort,
    *,
    market_data: Optional[MarketDataPort] = None,
    broker: Any = None,
    ledger: Any = None,
    notifier: Optional[NotifierPort] = None,
    warehouse: Optional[Warehouse] = None,
    db_path: Optional[str | Path] = None,
    initial_equity: Optional[float] = None,
    event_bus: Optional[EventBus] = None,
    kill_switch: Any = None,
) -> Platform:
    mode = str(mode).strip().lower()
    if mode not in _VALID_MODES:
        raise ValueError(f"mode 必须是 {_VALID_MODES}，当前: {mode!r}")
    if mode == "live":
        raise NotImplementedError("live 券商适配器尚未接入；禁止静默使用模拟成交")

    bus = event_bus or EventBus()
    if warehouse is None and mode == "backtest":
        warehouse = Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
    if market_data is None:
        if mode == "backtest":
            if warehouse is None:
                raise ValueError("backtest 模式需要 warehouse")
            market_data = WarehouseMarketDataAdapter(warehouse)
        else:
            market_data = TushareMarketDataAdapter(TushareBatchClient())

    if ledger is None:
        ledger = SqliteLedgerAdapter(
            db_path=db_path,
            initial_equity=initial_equity if initial_equity is not None else Config.ACCOUNT_EQUITY,
        )
    if broker is None:
        broker = SimBroker()

    order_service = OrderService(broker, ledger) if mode in ("backtest", "paper") else None
    profile = allocation_profile(registry)
    allocator = AllocateCapital(registry, cash_buffer_pct=profile.cash_buffer,
                                max_portfolio_heat_pct=profile.heat)
    allocator.max_gross_exposure = profile.gross
    allocator.max_positions_per_strategy = max(
        (s.metadata.risk_profile.get("max_positions", 3) for s in registry.enabled()), default=3)
    risk = RiskManager(RiskLimits(max_gross_exposure=profile.gross,
                                  min_cash_buffer_pct=profile.cash_buffer))
    kernel = TradingKernel(
        market_data=market_data,
        broker=broker,
        ledger=ledger,
        clock=SystemClock(),
        calendar=calendar,
        registry=registry,
        event_bus=bus,
        allocator=allocator,
        risk=risk,
        order_service=order_service,
        kill_switch=kill_switch,
    )
    daily_cycle = RunDailyCycle(
        market_data=market_data,
        registry=registry,
        broker=broker,
        ledger=ledger,
        clock=SystemClock(),
        notifier=notifier,
        event_bus=bus,
        execution_enabled=mode in ("backtest", "paper"),
    )
    return Platform(
        mode=mode,
        kernel=kernel,
        daily_cycle=daily_cycle,
        market_data=market_data,
        broker=broker,
        ledger=ledger,
        warehouse=warehouse,
    )
