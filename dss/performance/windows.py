"""成交按退出日，净收益按权益变动，归因按开仓版本。无网络、数据库或系统时钟。"""
from itertools import groupby
from math import isfinite
from statistics import mean

from dss.performance.metrics import balances_match, compute_trade_metrics, _max_drawdown


def _stats(rows, prior, key=None):
    def parts(point):
        if point is None:
            return ()
        groups = point["groups"]
        return groups.values() if key is None else ([groups[key]] if key in groups else ())

    def amount(point, field):
        return sum(g[field] for g in parts(point))

    initial = rows[0]["initial"]

    def nav(point):
        if point is None:
            return initial
        return point["equity"] if key is None else initial + amount(point, "net_pnl")

    start = nav(prior)
    equity = [nav(p) for p in rows]
    if start <= 0 or not all(isfinite(x) and x > 0 for x in [start, *equity]):
        raise ValueError("净值无效，无法计算分期绩效")
    trades = [trade for row in rows for g in parts(row) for trade in g["trades"]]
    amounts = [pnl for pnl, _ in trades]
    gains = sum(x for x in amounts if x > 0)
    losses = -sum(x for x in amounts if x < 0)
    raw = compute_trade_metrics([pct for _, pct in trades])
    stats = {k: raw[k] for k in ("count", "wins", "win_rate", "avg_pnl_pct", "t_stat",
                                 "ci95_low", "ci95_high", "small_sample", "payoff_ratio")}
    if not trades:
        stats.update(win_rate=None, avg_pnl_pct=None, t_stat=None, ci95_low=None, ci95_high=None)
    net = round(equity[-1]-start, 2)
    fees = round(sum(amount(p, "fees") for p in rows), 2)
    slip = round(sum(amount(p, "slippage") for p in rows), 2)
    realized = round(amount(rows[-1], "realized") - amount(prior, "realized"), 2)
    exposure = [amount(p, "exposure") / p["equity"] for p in rows]
    held = [value > 0 for value in exposure]
    longest = max((len(list(g)) for active, g in groupby(held) if not active), default=0)
    # 首次观测没有前收时，只比较首个共同观测点到末日，保留含首日成本的完整净收益。
    anchor = prior or rows[0]
    market = [anchor["benchmark"], *(p["benchmark"] for p in rows)]
    comparable = (anchor["date"] != rows[-1]["date"] and
                  all(v is not None and isfinite(v) and v > 0 for v in market))
    benchmark = 100*(market[-1]/market[0]-1) if comparable else None
    matched = 100*(equity[-1]/nav(anchor)-1) if comparable else None
    stats.update(
        days=len(rows), net_pnl=net, return_pct=round(100*(equity[-1]/start-1), 4),
        realized_pnl=realized, unrealized_change=round(net-realized, 2),
        profit_factor=round(gains/losses, 4) if losses else None,
        expectancy=round(mean(amounts), 2) if amounts else None,
        fees=fees, slippage=slip, total_costs=round(fees+slip, 2),
        gross_pnl=round(net+fees+slip, 2), double_cost_net=round(net-fees-slip, 2),
        orders=sum(amount(p, "orders") for p in rows),
        held_days=sum(held), longest_flat=longest, avg_exposure_pct=round(mean(exposure)*100, 4),
        max_drawdown_pct=_max_drawdown([v/start for v in equity]),
        benchmark_from=anchor["date"] if comparable else None,
        benchmark_pct=round(benchmark, 4) if comparable else None,
        matched_return_pct=round(matched, 4) if comparable else None,
        excess_pct=round(matched-benchmark, 4) if comparable else None)
    return stats


def period(points, length=None):
    """按有效观测日切片，区间开始前的快照只提供基数。缺交易日绝不填零。"""
    if not points or (length is not None and length < 1):
        raise ValueError("需要非空的正长度窗口")
    n = length or len(points)
    rows = points[-n:]
    prior = points[-n-1] if len(points) > n else None
    gaps = []
    previous = prior
    for row in rows:
        if previous and (row["date"] <= previous["date"] or row["kind"] != previous["kind"]
                         or row["initial"] != previous["initial"]):
            raise ValueError("绩效序列重复、乱序或口径不符")
        if previous and row["previous_day"] != previous["date"]:
            gaps.append(row["date"])
        if row["blocked"] or row.get("outside_session"):
            gaps.append(row["date"])
        previous = row
    groups = {}
    for key in sorted({k for r in rows for k in r["groups"]}):
        # 版本启用前的历史不能增加该版本的样本长度。
        i = next(i for i, p in enumerate(rows) if key in p["groups"])
        g = rows[i]["groups"][key]
        # 退出后账本仍保留该版本累计损益，不能把停用后的日子算成连续空仓。
        last = max((j for j, p in enumerate(rows) if key in p["groups"] and (
            p["groups"][key]["run_id"] == p["run_id"] or p["groups"][key]["orders"]
            or p["groups"][key]["exposure"] or p["groups"][key]["trades"])), default=-1)
        if last < 0:
            if prior is not None or not g["net_pnl"]:
                continue
            last = i
        metrics = _stats(rows[i:last+1], rows[i-1] if i else prior, key)
        groups[key] = dict(metrics, strategy_id=g["strategy_id"], version=g["version"],
                           run_id=g["run_id"], start=rows[i]["date"], end=rows[last]["date"])
    total = _stats(rows, prior)
    if not balances_match(sum(g["net_pnl"] for g in groups.values()), total["net_pnl"]):
        raise ValueError("窗口分版本损益对账失败")
    return dict(start=rows[0]["date"], end=rows[-1]["date"], complete=len(rows)==n and not gaps,
                gaps=gaps, total=total, groups=groups)


def rolling_report(points):
    if not points:
        return {"windows": {}, "warnings": ["缺少有效 14:30 模拟样本"]}
    current = points[-1]["run_id"]
    days = 0
    for row in reversed(points):
        if row["run_id"] != current:
            break
        days += 1
    windows = {str(n): period(points, n) for n in (20, 60, 120)}
    windows["all"] = period(points)
    windows["current"] = period(points, days)
    warnings = []
    if windows["all"]["gaps"]:
        warnings.append("观测日不连续，跨缺口收益不能解释为连续交易结果")
    if windows["all"]["total"]["benchmark_pct"] is None:
        warnings.append("沪深300有效对照不足，缺少同区间超额证据")
    return dict(windows=windows, run_id=current, warnings=warnings)
