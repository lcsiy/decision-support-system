"""实盘上线门槛。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Tuple


@dataclass(frozen=True)
class LiveGateConfig:
    min_trades: int = 100
    min_expectancy_pct: float = 0.0
    max_drawdown_pct: float = 15.0
    min_t_stat: float = 2.0
    min_paper_weeks: int = 0
    min_dsr: float = 0.95
    max_pbo: float = 0.50
    require_cost_stress: bool = True


def check_live_gate(
    metrics: dict,
    paper_weeks: int = 0,
    config: LiveGateConfig | None = None,
) -> Tuple[bool, Tuple[str, ...]]:
    cfg = config or LiveGateConfig()
    reasons = []
    count = int(metrics.get("count", 0) or 0)
    expectancy = float(metrics.get("avg_pnl_pct", 0) or 0)
    drawdown = abs(float(metrics.get("max_drawdown_pct", 0) or 0))
    t_stat = float(metrics.get("t_stat", 0) or 0)

    if count < cfg.min_trades:
        reasons.append(f"样本 {count} < 门槛 {cfg.min_trades}")
    if expectancy <= cfg.min_expectancy_pct:
        reasons.append(f"扣费后期望 {expectancy:.3f}% <= {cfg.min_expectancy_pct:.3f}%")
    if drawdown > cfg.max_drawdown_pct:
        reasons.append(f"最大回撤 {drawdown:.2f}% > {cfg.max_drawdown_pct:.2f}%")
    if t_stat < cfg.min_t_stat:
        reasons.append(f"t 统计 {t_stat:.2f} < {cfg.min_t_stat:.2f}")
    if paper_weeks < cfg.min_paper_weeks:
        reasons.append(f"纸面交易 {paper_weeks} 周 < {cfg.min_paper_weeks} 周")
    if "dsr" in metrics and float(metrics["dsr"]) < cfg.min_dsr:
        reasons.append(f"DSR {float(metrics['dsr']):.3f} < {cfg.min_dsr:.3f}")
    if "pbo" in metrics and float(metrics["pbo"]) > cfg.max_pbo:
        reasons.append(f"PBO {float(metrics['pbo']):.3f} > {cfg.max_pbo:.3f}")
    if cfg.require_cost_stress and metrics.get("cost_stress_positive") is False:
        reasons.append("2 倍成本压力后期望转负")

    return (len(reasons) == 0), tuple(reasons)


def check_promotion_gate(
    *,
    backtest_ok: bool,
    shadow_passed: bool,
    shadow_days: int,
    paper_weeks: int = 0,
    min_shadow_days: int = 20,
    min_paper_weeks: int = 8,
) -> Tuple[bool, Tuple[str, ...]]:
    """v2 晋升闸门：支持真实券商严格门槛，也支持按配置放开时间约束。"""
    reasons = []
    if not backtest_ok:
        reasons.append("回测未过门槛")
    if not shadow_passed:
        reasons.append("shadow 一致率未过门槛")
    if int(shadow_days) < int(min_shadow_days):
        reasons.append(f"shadow {shadow_days} 日 < {min_shadow_days} 日")
    if int(paper_weeks) < int(min_paper_weeks):
        reasons.append(f"paper {paper_weeks} 周 < {min_paper_weeks} 周")
    return (len(reasons) == 0), tuple(reasons)


def check_advisory_gate(
    *,
    kill_switch_active: bool = False,
    data_ok: bool = True,
) -> Tuple[bool, Tuple[str, ...]]:
    """无券商自动下单的参考/模拟运行闸门：无长周期等待锁，只检查数据与 kill switch。"""
    reasons = []
    if kill_switch_active:
        reasons.append("kill switch 已触发")
    if not data_ok:
        reasons.append("关键行情数据不可用")
    return (len(reasons) == 0), tuple(reasons)


def check_portfolio_gate(
    strategy_metrics: Dict[str, dict],
    paper_weeks: int = 0,
    config: LiveGateConfig | None = None,
) -> Tuple[bool, Dict[str, Tuple[str, ...]]]:
    """组合门槛：每个策略都必须过门槛，任一失败则组合不得 live。"""
    cfg = config or LiveGateConfig()
    results = {
        sid: check_live_gate(metrics, paper_weeks=paper_weeks, config=cfg)
        for sid, metrics in strategy_metrics.items()
    }
    return all(ok for ok, _ in results.values()) and bool(results), {
        sid: reasons for sid, (_, reasons) in results.items()
    }
