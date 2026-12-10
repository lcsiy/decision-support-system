"""事件驱动日频回测：复用 regime/风控/仓位/费用/T+1/涨跌停内核。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from dss.backtest.broker import SimBroker
from dss.backtest.data import PointInTimeStore
from dss.data_layer.market_rules import price_limits
from dss.data_layer.trading_calendar import TradeCalendar
from dss.ledger.fees import FeeModel
from dss.performance.metrics import compute_trade_metrics
from dss.risk_management import (
    PositionSizer,
    PositionSnapshot,
    RiskConfig,
    RiskStateMachine,
    SizeRequest,
    SizingConfig,
)


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 1_000_000.0
    risk_per_trade_pct: float = 0.005
    max_position_pct: float = 0.10
    max_positions: int = 3
    stop_loss_pct: float = 0.05
    slippage_bps: float = 5.0
    position_weight: float = 1.0 / 3.0


@dataclass
class BacktestResult:
    trades: List[dict]
    equity_curve: List[dict]
    metrics: dict
    final_cash: float
    final_equity: float
    fills: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "trades": self.trades,
            "equity_curve": self.equity_curve,
            "metrics": self.metrics,
            "final_cash": self.final_cash,
            "final_equity": self.final_equity,
            "fills": self.fills,
        }


Strategy = Callable[[str, Dict[str, dict], SimBroker], Optional[List[dict]]]


def run_backtest(
    store: PointInTimeStore,
    strategy: Strategy,
    *,
    start_date: str,
    end_date: str,
    calendar: Optional[TradeCalendar] = None,
    config: Optional[BacktestConfig] = None,
    fee_model: Optional[FeeModel] = None,
) -> BacktestResult:
    cfg = config or BacktestConfig()
    broker = SimBroker(
        initial_cash=cfg.initial_cash,
        fee_model=fee_model,
        slippage_bps=cfg.slippage_bps,
        calendar=calendar,
    )
    risk = RiskStateMachine(RiskConfig(
        stop_loss_pct=cfg.stop_loss_pct,
        max_hold_days=10,
    ))
    sizer = PositionSizer(SizingConfig(
        risk_per_trade_pct=cfg.risk_per_trade_pct,
        max_position_pct=cfg.max_position_pct,
        max_sector_pct=1.0,
        max_gross_exposure=1.0,
    ))

    equity_curve: List[dict] = []
    dates = [d for d in store.dates() if str(start_date) <= d <= str(end_date)]

    for date in dates:
        bars = store.bars_on(date)
        prices = {code: float(bar.get("close", 0)) for code, bar in bars.items()}
        broker.mark(prices)

        # 1) 规则退出（硬止损/时间/移动止盈/盈利转亏损）
        for code in list(broker.positions):
            bar = bars.get(code)
            if not bar:
                continue
            pos = broker.positions[code]
            pre_close = float(bar.get("pre_close") or bar.get("close") or 0)
            _, down = price_limits(pre_close, code, pos.name) if pre_close > 0 else (None, None)
            snapshot = PositionSnapshot(
                ts_code=code,
                entry_date=pos.entry_date,
                entry_price=pos.entry_price,
                current_price=float(bar.get("close") or 0),
                trade_date=date,
                stop_price=pos.stop_price,
                highest_price=pos.highest_price,
                limit_down_price=down,
                suspended=bool(bar.get("suspended", False)),
            )
            decision = risk.evaluate(snapshot, calendar)
            if decision.action == "SELL":
                broker.sell(
                    date, code, float(bar.get("close") or 0), pre_close,
                    reason=decision.reason,
                    volume=float(bar.get("volume") or 1),
                    suspended=bool(bar.get("suspended", False)),
                )

        # 2) 策略买入
        signals = strategy(date, bars, broker) or []
        for signal in signals:
            if len(broker.positions) >= cfg.max_positions:
                break
            code = signal.get("ts_code")
            bar = bars.get(code)
            if not bar:
                continue
            entry = float(bar.get("close") or 0)
            if entry <= 0:
                continue
            stop = round(entry * (1 - cfg.stop_loss_pct), 3)
            equity = broker.equity(prices)
            size = sizer.size(SizeRequest(equity=equity, entry_price=entry, stop_price=stop))
            qty = int(signal.get("qty") or size.shares or 0)
            broker.buy(
                date, code, entry, float(bar.get("pre_close") or entry), qty,
                stop_price=stop,
                name=bar.get("name", ""),
                volume=float(bar.get("volume") or 1),
                suspended=bool(bar.get("suspended", False)),
            )

        equity_curve.append({
            "date": date,
            "equity": broker.equity(prices),
            "cash": round(broker.cash, 2),
            "positions": len(broker.positions),
        })

    metrics = compute_trade_metrics(
        [t["pnl_pct"] for t in broker.trades],
        weight=cfg.position_weight,
        initial_equity=cfg.initial_cash,
    )
    return BacktestResult(
        trades=broker.trades,
        equity_curve=equity_curve,
        metrics=metrics,
        final_cash=round(broker.cash, 2),
        final_equity=equity_curve[-1]["equity"] if equity_curve else cfg.initial_cash,
        fills=[f.__dict__ for f in broker.fills],
    )
