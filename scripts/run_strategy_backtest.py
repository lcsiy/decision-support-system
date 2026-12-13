#!/usr/bin/env python3
"""按策略跑 3 年 + walk-forward 回测，输出指标/门槛报告。

前置：warehouse 已有 daily/daily_basic/limit_list/suspend/stock_st/breadth/index_daily。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.backtest.gates import check_live_gate, assess_evidence
from dss.backtest.prepare import build_regime_states, load_panel_from_warehouse
from dss.backtest.strategy_backtest import StrategyBacktestConfig, run_strategy_backtest
from dss.config import Config
from dss.platform_cli import load_strategy_registry
from dss.performance.trials import register_research
from dss.data_layer.warehouse import Warehouse
from dss.strategies.momentum import MomentumDailyStrategy
from dss.strategies.momentum_v2 import MomentumDailyV2
from dss.strategies.momentum_uptrend_v3 import MomentumUptrendV3
from dss.strategies.oversold_reversal import OversoldReversalStrategy
from dss.strategies.oversold_reversal_v2 import OversoldReversalV2
from dss.strategies.reversal_lowliq import ReversalLowLiquidityStrategy
from dss.strategies.short_rotation import (
    AdaptivePullbackRotation, AdaptiveQuietRotation, QuietRotation, PullbackRotation, SizeRotation,
)
from dss.strategies.trend_pullback import TrendPullbackStrategy
from dss.strategies.trend_pullback_v2 import TrendPullbackV2


def strategy_by_name(name: str):
    registry, _, _ = load_strategy_registry()
    if any(s.metadata.strategy_id == name for s in registry.all()):
        return registry.get(name)
    return {
        "momentum-daily-v1": MomentumDailyStrategy,
        "momentum-daily-v2": MomentumDailyV2,
        "momentum-uptrend-v3": MomentumUptrendV3,
        "trend-pullback-v1": TrendPullbackStrategy,
        "trend-pullback-v2": TrendPullbackV2,
        "oversold-reversal-v1": OversoldReversalStrategy,
        "oversold-reversal-v2": OversoldReversalV2,
        "reversal-lowliq-v1": ReversalLowLiquidityStrategy,
        "adaptive-quiet-v1": AdaptiveQuietRotation,
        "adaptive-pullback-v1": AdaptivePullbackRotation,
        "quiet-rotation-v1": QuietRotation,
        "size-rotation-v1": SizeRotation,
        "pullback-rotation-v1": PullbackRotation,
    }[name]()


def main() -> int:
    parser = argparse.ArgumentParser(description="策略回测")
    parser.add_argument("--strategy", required=True, choices=[
        "momentum-daily-v1", "momentum-daily-v2", "momentum-uptrend-v3",
        "trend-pullback-v1", "trend-pullback-v2",
        "oversold-reversal-v1", "oversold-reversal-v2",
        "adaptive-quiet-v1", "adaptive-pullback-v1", "guarded-quiet-v1", "guarded-size-v1", "size-switch-v1",
        "reversal-lowliq-v1", "quiet-rotation-v1", "size-rotation-v1", "pullback-rotation-v1",
    ])
    parser.add_argument("--start", default="20230101")
    parser.add_argument("--end", default="20251231")
    parser.add_argument("--initial-cash", type=float, default=100_000.0)
    parser.add_argument("--risk-per-trade", type=float, help="覆盖单笔风险比例，如 0.0035")
    parser.add_argument("--max-positions", type=int, default=3)
    parser.add_argument("--continuous", action="store_true", help="仅回测记录账户暂停，继续按策略交易")
    parser.add_argument("--paper-weeks", type=int, default=0)
    args = parser.parse_args()

    warehouse = Warehouse.read_only(Config.DATA_DIR / "warehouse" / "market.db")
    try:
        panel = load_panel_from_warehouse(warehouse, args.start, args.end)
        states = build_regime_states(panel, warehouse)
    finally:
        warehouse.close()

    result = run_strategy_backtest(
        panel, states, strategy_by_name(args.strategy),
        start_date=args.start, end_date=args.end,
        config=StrategyBacktestConfig(
            initial_cash=args.initial_cash,
            max_positions=args.max_positions,
            risk_per_trade_pct=args.risk_per_trade,
            observe_pause=args.continuous,
        ),
    )
    evidence = {**result.metrics, "cost_stress_positive": result.cost_stress_positive}
    # 单独一轮无法推断所有历史参数尝试次数，单次 DSR 仅作为诊断。
    gate_ok, gate_reasons = check_live_gate(evidence, paper_weeks=args.paper_weeks)
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "strategy": args.strategy,
        "continuous": args.continuous,
        "start": args.start,
        "end": args.end,
        "metrics": result.metrics,
        "dsr": result.dsr,
        "cost_stress_metrics": result.cost_stress_metrics,
        "cost_stress_positive": result.cost_stress_positive,
        "mfe_mae": result.mfe_mae,
        "final_equity": result.final_equity,
        "gate_ok": gate_ok,
        "assessment": assess_evidence(evidence, paper_weeks=args.paper_weeks),
        "gate_reasons": list(gate_reasons),
        "trade_count": len(result.trades),
        "trade_pnls": [t["pnl_pct"] for t in result.trades],
        "trades": result.trades,
        "equity_curve_tail": result.equity_curve[-5:],
    }
    out_dir = _PROJECT_ROOT / "data" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "_continuous" if args.continuous else ""
    out = out_dir / f"backtest_{args.strategy}_{args.start}_{args.end}{suffix}.json"
    report["trial_id"] = register_research(
        Config.DATA_DIR/"validation", args.strategy,
        dict(arguments=vars(args), config_hash=load_strategy_registry()[2]),
        {k: v for k, v in report.items() if k not in {"generated_at", "trades"}})
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"WROTE {out}")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
