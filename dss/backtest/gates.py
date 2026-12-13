"""实盘上线门槛。"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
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
    min_held_ratio: float = .60
    max_flat_days: int = 20


def assess_evidence(metrics: dict, paper_weeks=0, config=None):
    """仅作研究评价。缺少证据与确实未达标分别呈现，不向日常交易发指令。"""
    cfg = config or LiveGateConfig()
    failures, missing = [], []
    if metrics.get("market_complete") is False:
        missing.append("行情覆盖不完整")

    def number(key, label, *, integer=False, probability=False):
        x = metrics.get(key)
        if (type(x) not in (float, int) or not isfinite(x)
                or (integer and (x < 0 or int(x) != x))
                or (probability and not 0 <= x <= 1)):
            missing.append(label)
            return None
        return x

    count = number("count", "平仓笔数", integer=True)
    if count is not None and count < cfg.min_trades:
        missing.append(f"样本 {count} < 门槛 {cfg.min_trades}")
    expectancy = number("avg_pnl_pct", "单笔扣费期望")
    if expectancy is not None and expectancy <= cfg.min_expectancy_pct:
        failures.append(f"扣费后期望 {expectancy:.3f}% <= {cfg.min_expectancy_pct:.3f}%")
    net = number("net_pnl", "账户净损益")
    if net is not None and net <= 0:
        failures.append("扣费后净损益非正")
    drawdown = number("max_drawdown_pct", "最大回撤")
    if drawdown is not None and abs(drawdown) > cfg.max_drawdown_pct:
        failures.append(f"最大回撤 {abs(drawdown):.2f}% > {cfg.max_drawdown_pct:.2f}%")
    t_stat = number("t_stat", "t 统计")
    if t_stat is not None and t_stat < cfg.min_t_stat:
        failures.append(f"t 统计 {t_stat:.2f} < {cfg.min_t_stat:.2f}")
    if type(paper_weeks) is not int or paper_weeks < cfg.min_paper_weeks:
        missing.append(f"纸面交易不足 {cfg.min_paper_weeks} 周")
    dsr = number("dsr", "DSR", probability=True)
    pbo = number("pbo", "PBO", probability=True)
    if dsr is not None and dsr < cfg.min_dsr:
        failures.append(f"DSR {dsr:.3f} < {cfg.min_dsr:.3f}")
    if pbo is not None and pbo > cfg.max_pbo:
        failures.append(f"PBO {pbo:.3f} > {cfg.max_pbo:.3f}")
    days = number("days", "交易日数", integer=True)
    held = number("held_days", "持仓日数", integer=True)
    flat = number("longest_flat", "最长空仓", integer=True)
    if days == 0 or (days and held is not None and flat is not None and
                     (held + flat > days or (held < days and flat == 0))):
        missing.append("持仓和空仓天数不一致")
    elif days and held is not None and held / days < cfg.min_held_ratio:
        failures.append(f"持仓日占比 {held/days:.1%} < {cfg.min_held_ratio:.0%}")
    if flat is not None and flat > cfg.max_flat_days:
        failures.append(f"连续空仓 {flat} 日 > {cfg.max_flat_days} 日")
    for key, label in (("cost_stress_positive", "2 倍成本压力"), ("out_of_sample_positive", "独立样本外")):
        if key == "cost_stress_positive" and not cfg.require_cost_stress:
            continue
        if metrics.get(key) is False:
            failures.append(label + "未通过")
        elif metrics.get(key) is not True:
            missing.append(label)
    return dict(status="未通过" if failures else "证据不足" if missing else "通过",
                failures=failures, missing=missing)


def check_live_gate(
    metrics: dict, paper_weeks: int = 0, config: LiveGateConfig | None = None,
) -> Tuple[bool, Tuple[str, ...]]:
    result = assess_evidence(metrics, paper_weeks, config)
    return result["status"] == "通过", tuple(result["failures"] + [
        f"证据不足 · {label}" for label in result["missing"]])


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
