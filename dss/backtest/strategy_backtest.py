"""多策略事件回测：本地特征面板 + 策略复盘/入场 + T+1/费用/涨跌停。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from contextlib import closing
from pathlib import Path
import sqlite3
from copy import deepcopy
from tempfile import TemporaryDirectory
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import pandas as pd

from dss.backtest.replay import PanelFeed, Replay, replay_day
from dss.kernel.registry import StrategyRegistry
from dss.backtest.validation import deflated_sharpe_ratio, sharpe_ratio, two_x_cost_stress
from dss.performance.metrics import account_metrics
from dss.ledger.fees import FeeModel
from dss.performance.metrics import compute_trade_metrics
from dss.performance.observations import read_observations
from dss.performance.windows import period
from dss.strategies.common import is_main_board


@dataclass(frozen=True)
class StrategyBacktestConfig:
    initial_cash: float = 100_000.0
    max_positions: int = 3
    risk_per_trade_pct: Optional[float] = None
    max_position_pct: float = 0.20
    slippage_bps: float = 0.0
    extra_cost_pct: float = 0.2
    observe_pause: bool = False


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

    # 单策略研究只替换注册表，复核、预算、风控、费用与账本仍走日常入口。
    strategy = deepcopy(strategy)
    meta = strategy.metadata
    strategy.metadata = replace(meta, risk_profile={
        **meta.risk_profile,
        "risk_per_trade_pct": (cfg.risk_per_trade_pct if cfg.risk_per_trade_pct is not None
                               else meta.risk_profile.get("risk_per_trade_pct", 0.005)),
        "max_position_pct": cfg.max_position_pct,
    })
    registry = StrategyRegistry()
    registry.register(strategy)
    replay = Replay(registry, max_positions=cfg.max_positions, observe_pause=cfg.observe_pause)
    fees = FeeModel(slippage_bps=FeeModel().slippage_bps + cfg.slippage_bps)
    sectors = dict(zip(df.ts_code, df.industry)) if "industry" in df else {}
    feed = PanelFeed(df, states_by_date, sectors)
    equity_curve, trades = [], []
    with TemporaryDirectory(prefix="dss-strategy-") as directory:
        for day in feed:
            result = replay_day(feed, directory, cfg.initial_cash, replay, fees)
            for sale in result["sells"]:
                cost = fees.net_pnl(sale["entry_price"], sale["exit_price"], sale["qty"])
                trades.append({
                    "ts_code": sale["ts_code"], "buy_date": sale["entry_date"], "sell_date": day,
                    "qty": sale["qty"], "buy_price": sale["entry_price"], "sell_price": sale["exit_price"],
                    "pnl_pct": sale["pnl_pct"], "pnl": sale["net_pnl"], "fees": cost["total_fees"],
                    "reason": sale["reason"],
                })
            equity_curve.append({"date": day, **result["account"], "positions": len(result["open_positions"])})
        path = Path(directory)/"ledger.db"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
            points = read_observations(conn, end_date, "replay")
        if len(points) != len(equity_curve):
            raise ValueError("单策略观察不完整")
        summary = period(points)
    pnls = [t["pnl_pct"] for t in trades]
    metrics = result["performance"]
    metrics.update(account_metrics([row["equity"] for row in equity_curve], cfg.initial_cash))
    metrics.update({k: summary["total"][k] for k in (
        "days", "held_days", "longest_flat", "avg_exposure_pct", "fees", "slippage",
        "total_costs", "gross_pnl", "double_cost_net", "benchmark_pct", "excess_pct")})
    metrics.update(run_id=result["run_id"], market_complete=summary["complete"])
    stressed = compute_trade_metrics(
        two_x_cost_stress(pnls, cfg.extra_cost_pct), weight=1.0 / cfg.max_positions,
    )
    dsr = deflated_sharpe_ratio(sharpe_ratio(pnls), len(pnls), trials=1) if pnls else 0.0
    mfe_mae = _compute_mfe_mae(panel, trades)
    return StrategyBacktestResult(
        trades=trades,
        equity_curve=equity_curve,
        metrics=metrics,
        final_equity=equity_curve[-1]["equity"] if equity_curve else cfg.initial_cash,
        cost_stress_metrics=stressed,
        dsr=dsr,
        cost_stress_positive=metrics["double_cost_net"] > 0 and sum(t["pnl"]-t["fees"] for t in trades) > 0,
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
