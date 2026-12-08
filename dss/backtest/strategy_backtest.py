"""多策略事件回测：本地特征面板 + 策略复盘/入场 + T+1/费用/涨跌停。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import pandas as pd

from dss.analysis_engine.features import row_to_features
from dss.backtest.broker import SimBroker
from dss.backtest.validation import deflated_sharpe_ratio, sharpe_ratio, two_x_cost_stress
from dss.domain.models import MarketSnapshot, Position, PositionStatus, SignalAction
from dss.domain.regime import (
    MediumTermRegimePolicy,
    MomentumRegimePolicy,
    OversoldRegimePolicy,
    ReversalRegimePolicy,
    UptrendMomentumPolicy,
)
from dss.ledger.fees import FeeModel
from dss.performance.metrics import compute_trade_metrics
from dss.risk_management.sizing import PositionSizer, SizeRequest, SizingConfig
from dss.strategies.common import is_main_board


@dataclass(frozen=True)
class StrategyBacktestConfig:
    initial_cash: float = 1_000_000.0
    max_positions: int = 3
    risk_per_trade_pct: float = 0.005
    max_position_pct: float = 0.20
    slippage_bps: float = 0.0
    extra_cost_pct: float = 0.2


@dataclass
class StrategyBacktestResult:
    trades: List[dict]
    equity_curve: List[dict]
    metrics: dict
    final_equity: float
    cost_stress_metrics: dict
    dsr: float
    cost_stress_positive: bool
    mfe_mae: Dict[str, float] = None

    def to_dict(self) -> dict:
        return {
            "trades": self.trades,
            "equity_curve": self.equity_curve,
            "metrics": self.metrics,
            "final_equity": self.final_equity,
            "cost_stress_metrics": self.cost_stress_metrics,
            "dsr": self.dsr,
            "cost_stress_positive": self.cost_stress_positive,
            "mfe_mae": self.mfe_mae or {},
        }


def _bar_values(row: pd.Series) -> Dict[str, Any]:
    return {
        "ts_code": str(row.get("ts_code", "")),
        "trade_date": str(row.get("trade_date", "")),
        "open": float(row.get("open") or 0),
        "high": float(row.get("high") or 0),
        "low": float(row.get("low") or 0),
        "close": float(row.get("close") or 0),
        "pre_close": float(row.get("prev_close") or row.get("close") or 0),
        "volume": float(row.get("vol") or 1),
        "suspended": bool(row.get("suspended", False)),
        "name": str(row.get("name", "") or ""),
    }


def _snapshot(date: str, features: Dict[str, Dict[str, Any]], state: Dict[str, Any]) -> MarketSnapshot:
    return MarketSnapshot(
        as_of=date, trade_date=date, source="warehouse_backtest",
        adjustment="none", is_intraday=False, features=features,
        index_state=dict(state),
    )


def run_strategy_backtest(
    panel: pd.DataFrame,
    states_by_date: Mapping[str, Dict[str, Any]],
    strategy: Any,
    *,
    start_date: str,
    end_date: str,
    config: Optional[StrategyBacktestConfig] = None,
) -> StrategyBacktestResult:
    cfg = config or StrategyBacktestConfig()
    if panel is None or panel.empty:
        raise ValueError("回测面板为空")
    df = panel[(panel["trade_date"].astype(str) >= str(start_date)) & (panel["trade_date"].astype(str) <= str(end_date))]
    df = df[df["ts_code"].astype(str).map(is_main_board)]
    if df.empty:
        raise ValueError("回测区间内无主板数据")

    broker = SimBroker(
        initial_cash=cfg.initial_cash,
        fee_model=FeeModel(),
        slippage_bps=cfg.slippage_bps,
    )
    sizer = PositionSizer(SizingConfig(
        risk_per_trade_pct=cfg.risk_per_trade_pct,
        max_position_pct=cfg.max_position_pct,
        max_sector_pct=1.0,
        max_gross_exposure=1.0,
    ))
    dates = sorted(df["trade_date"].astype(str).unique())
    date_index = {d: i for i, d in enumerate(dates)}
    policies = {
        "momentum-v1": MomentumRegimePolicy(),
        "oversold-v1": OversoldRegimePolicy(),
        "medium-term-v1": MediumTermRegimePolicy(),
        "uptrend-momentum-v1": UptrendMomentumPolicy(),
        "reversal-v1": ReversalRegimePolicy(),
    }
    policy = policies.get(str((strategy.metadata.regime_policy or {}).get("policy", "")))
    equity_curve: List[dict] = []

    for date, day_df in df.groupby("trade_date", sort=True):
        date = str(date)
        features = {
            str(row["ts_code"]): row_to_features(row)
            for _, row in day_df.iterrows()
        }
        bars = {str(row["ts_code"]): _bar_values(row) for _, row in day_df.iterrows()}
        prices = {code: bar["close"] for code, bar in bars.items()}
        broker.mark(prices)
        state = dict(states_by_date.get(date) or {})

        # 1) 策略复核退出
        held_map = {
            code: date_index.get(date, 0) - date_index.get(str(pos.entry_date), date_index.get(date, 0))
            for code, pos in broker.positions.items()
        }
        state["trading_days_map"] = held_map
        snap = _snapshot(date, features, state)
        for code in list(broker.positions):
            pos = broker.positions[code]
            f = features.get(code)
            if f is None:
                continue
            domain_pos = Position(
                position_id=code, strategy_id=strategy.metadata.strategy_id,
                sleeve_id="backtest", ts_code=code, qty=pos.qty,
                entry_price=pos.entry_price, entry_date=pos.entry_date,
                stop_price=pos.stop_price, highest_price=pos.highest_price,
            )
            review = strategy.review_position(domain_pos, snap)
            if review.action != SignalAction.SELL:
                continue
            bar = bars[code]
            # 隔夜跳空：开盘已跌破止损则按开盘价成交
            exit_price = bar["open"] if bar["open"] > 0 and bar["open"] <= pos.stop_price else bar["close"]
            broker.sell(
                date, code, exit_price, bar["pre_close"],
                reason=review.reason,
                volume=bar["volume"], suspended=bar["suspended"],
            )

        # 2) 策略入场（受该策略 regime policy 约束）
        decision = None
        if policy is not None and state.get("snapshot") is not None:
            decision = policy.evaluate(state["snapshot"])
        allow_new = decision.allow_new if decision is not None else True
        size_multiplier = decision.size_multiplier if decision is not None else 1.0
        portfolio = {
            "equity": broker.equity(prices),
            "cash": broker.cash,
            "positions": [{"ts_code": p.ts_code} for p in broker.positions.values()],
        }
        signals = strategy.generate_signals(snap, portfolio) or []
        for signal in signals:
            if not allow_new:
                break
            if len(broker.positions) >= cfg.max_positions:
                break
            if signal.ts_code in broker.positions:
                continue
            bar = bars.get(signal.ts_code)
            if bar is None or bar["suspended"]:
                continue
            entry = float(signal.entry_price or bar["close"])
            stop = float(signal.stop_price or entry * 0.95)
            if entry <= 0 or stop >= entry:
                continue
            size = sizer.size(SizeRequest(
                equity=broker.equity(prices), entry_price=entry, stop_price=stop,
            ))
            if not size.approved:
                continue
            qty = int(size.shares * float(size_multiplier)) // 100 * 100
            if qty <= 0:
                continue
            broker.buy(
                date, signal.ts_code, entry, bar["pre_close"], qty,
                stop_price=stop, name=bar["name"], volume=bar["volume"],
                suspended=bar["suspended"],
            )

        equity_curve.append({
            "date": date, "equity": broker.equity(prices),
            "cash": round(broker.cash, 2), "positions": len(broker.positions),
        })

    pnls = [float(t["pnl_pct"]) for t in broker.trades]
    metrics = compute_trade_metrics(pnls, weight=1.0 / cfg.max_positions)
    stressed = compute_trade_metrics(
        two_x_cost_stress(pnls, cfg.extra_cost_pct), weight=1.0 / cfg.max_positions,
    )
    dsr = deflated_sharpe_ratio(sharpe_ratio(pnls), len(pnls), trials=1) if pnls else 0.0
    mfe_mae = _compute_mfe_mae(panel, broker.trades)
    return StrategyBacktestResult(
        trades=broker.trades,
        equity_curve=equity_curve,
        metrics=metrics,
        final_equity=equity_curve[-1]["equity"] if equity_curve else cfg.initial_cash,
        cost_stress_metrics=stressed,
        dsr=dsr,
        cost_stress_positive=metrics["avg_pnl_pct"] > 0 and stressed["avg_pnl_pct"] > 0,
        mfe_mae=mfe_mae,
    )


def _compute_mfe_mae(panel: pd.DataFrame, trades: List[dict]) -> Dict[str, float]:
    if not trades:
        return {"mfe_pct": 0.0, "mae_pct": 0.0}
    by_code = {code: g for code, g in panel.groupby("ts_code", sort=False)}
    mfes, maes = [], []
    for trade in trades:
        group = by_code.get(trade["ts_code"])
        if group is None:
            continue
        rows = group[
            (group["trade_date"].astype(str) >= str(trade["buy_date"]))
            & (group["trade_date"].astype(str) <= str(trade["sell_date"]))
        ]
        if rows.empty:
            continue
        entry = float(trade["buy_price"])
        if entry <= 0:
            continue
        mfes.append((float(rows["high"].max()) - entry) / entry * 100)
        maes.append((float(rows["low"].min()) - entry) / entry * 100)
    return {
        "mfe_pct": round(sum(mfes) / len(mfes), 3) if mfes else 0.0,
        "mae_pct": round(sum(maes) / len(maes), 3) if maes else 0.0,
    }
