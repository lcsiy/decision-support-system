"""观测和预警。返回普通报告，不连接风控、注册表或下单服务。"""
from datetime import datetime
from math import isfinite

from dss.performance.continuity import project, stage_start, change
from dss.performance.windows import rolling_report, period

# 百分点差异只作为人工复核线，均不修改风控或策略预算。
LIMITS = {"return_pct": 5., "max_drawdown_pct": 5., "win_rate": 10.,
          "avg_exposure_pct": 20., "avg_pnl_pct": 1.}
LABELS = {"return_pct": "净收益", "max_drawdown_pct": "回撤", "win_rate": "胜率",
          "avg_exposure_pct": "平均仓位", "avg_pnl_pct": "单笔期望"}


def registered(reference, first):
    """以真实登记时间防止盘后补做回放被认作事前验证。旧记录缺时分时只接受更早日期。"""
    if not reference or reference.get("run_id") != first.get("software_run", first["run_id"]):
        return False
    if (not reference.get("cutoff") or reference["cutoff"] >= first["date"]
            or reference.get("validation_end", "") >= first["date"]):
        return False
    stamp = reference.get("registered_at")
    if stamp:
        return stamp < first["date"] + "143000"
    return bool(reference.get("created") and reference["created"] < first["date"])


def forward_window(points, reference):
    # 每次连续运行阶段的前 60 个有效日固定留存，不能在看完结果后挑选起止日。
    sequence = points[stage_start(points):]
    def mixed(p):
        return any(g["run_id"] != points[-1]["run_id"] and (g["exposure"] or g["orders"])
                   for g in p["groups"].values())

    # 只排除开头尚未完成交接的观测。首个纯净日后再混入旧仓，不能重选窗口。
    transition = next((i for i, p in enumerate(sequence) if not mixed(p)), len(sequence))
    first = sequence[transition:transition+60]
    foreign = not first or any(map(mixed, first))
    prospective = registered(reference, sequence[0])
    stop = len(points)-len(sequence)+transition+len(first)
    sample = period(points[:stop], len(first)) if first else None
    ready = bool(prospective and len(first) == 60 and sample["complete"] and not foreign
                 and sample["total"]["benchmark_pct"] is not None)
    return dict(start=sequence[0]["date"], end=points[stop-1]["date"], days=len(first),
                registration_run=sequence[0].get("software_run", sequence[0]["run_id"]),
                transition_days=transition, sample_start=first[0]["date"] if first else None,
                registered_before_start=bool(prospective), mixed=foreign,
                status="已收集" if ready else "证据不足", metrics=sample["total"] if sample else None,
                out_of_sample_positive=(sample["total"]["net_pnl"] > 0 if ready else None))


def continuous_report(points, day, identities, reference_for):
    points = [p for p in points if p["kind"] == "paper_1430" and p["date"] <= day]
    if not points:
        return monitor([], day)

    def reference(rows):
        return reference_for(rows[stage_start(rows)]["software_run"])

    portfolio = project(points, identities)
    summary = monitor(portfolio, day, reference(portfolio))
    run = points[-1]["run_id"]
    summary.update(software_run=run, change=change(portfolio, identities), strategies={})
    for sid, key in identities.get(run, {}).get("strategies", {}).items():
        rows = project(points, identities, sid)
        forward = forward_window(rows, reference(rows))
        summary["strategies"][sid] = dict(forward, validation_id=key, change=change(rows, identities))
    return summary


def monitor(points, day, reference=None):
    points = [p for p in points if p["kind"] == "paper_1430" and p["date"] <= day]
    report = rolling_report(points)
    report.update(as_of=day, deviations={}, deviation_alerts=[], reference=None, forward=None)
    if not points:
        return report
    windows, alerts = report["windows"], report["warnings"]
    if points[-1]["date"] != day:
        alerts.append(f"当日无有效 14:30 记录，统计截至 {points[-1]['date']}")
    week = datetime.strptime(day, "%Y%m%d").isocalendar()[:2]
    week_days = sum(datetime.strptime(p["date"], "%Y%m%d").isocalendar()[:2] == week for p in points)
    if week_days:
        windows["week"] = period(points, week_days)
    current = windows["current"]
    forward = forward_window(points, reference)
    report["forward"] = forward
    transition = forward["transition_days"]
    prospective = forward["registered_before_start"]
    if current["total"]["small_sample"]:
        alerts.append("当前运行阶段平仓不足 30 笔，样本不足以判断稳定性")
    if transition:
        alerts.append(f"版本交接 {transition} 日已单独保留，不计入前向样本")
    if forward["days"] and forward["mixed"]:
        alerts.append("本阶段包含以前版本的持仓，前向样本单独标记")
    if current["total"]["longest_flat"] > 20:
        alerts.append("当前运行阶段连续空仓超过 20 个观测日，请核对暂停或数据缺失")
    for label in ("20", "60", "120"):
        view = windows[label]
        if not view["complete"]:
            continue
        for key, row in [("组合", view["total"]), *view["groups"].items()]:
            if key != "组合" and (row["run_id"] != report["run_id"] or row["days"] < int(label)):
                continue
            if row["count"] >= 10 and row["net_pnl"] < 0 and (
                    row["profit_factor"] is not None and row["profit_factor"] < 1):
                alerts.append(f"{key.split('@')[0]}近 {label} 日走弱，净亏损且利润因子低于 1")
        if view["total"]["held_days"] < .6*int(label):
            alerts.append(f"近 {label} 日持仓不足 60%，请核对交易连续性")

    if not prospective:
        alerts.append("缺少同版本且早于本阶段的历史对照，暂不评价回放偏差")
        return report
    report["reference"] = {k: reference.get(k) for k in
                           ("run_id", "cutoff", "validation_end", "created", "trial", "registered_at", "market_gaps")}
    if reference.get("market_gaps"):
        alerts.append("历史对照含复牌缺价，偏差仅供观察")
    for label in ("20", "60", "120"):
        view = windows[label]
        baseline = reference["windows"].get(label)
        if not (view["complete"] and view["total"]["benchmark_pct"] is not None
                and baseline and baseline["complete"]
                and current["total"]["days"] >= int(label)
                and baseline["total"]["days"] == int(label)):
            continue
        if any(g["run_id"] != report["run_id"] and (g["orders"] or g["held_days"] or g["net_pnl"])
               for g in view["groups"].values()):
            continue
        deltas = {}
        for k, tolerance in LIMITS.items():
            a, b = view["total"].get(k), baseline["total"].get(k)
            if a is None or b is None or not (isfinite(a) and isfinite(b)):
                continue
            delta = round(a-b, 4)
            deltas[k] = delta
            if abs(delta) >= tolerance:
                message = f"近 {label} 日与历史日线的{LABELS[k]}偏差 {delta:+.2f} 个百分点"
                alerts.append(message)
                report["deviation_alerts"].append(message)
        report["deviations"][label] = deltas
    if not report["deviations"]:
        alerts.append("暂无同版本完整可比窗口，检查样本天数、缺日和跨版本持仓")
    return report


def _value(v, suffix=""):
    return "—" if v is None else f"{v:,.2f}{suffix}"


def render(report, *, detailed=False):
    """日报展示组合，周报补充各买入版本与费用明细。"""
    lines = [f"# 模拟绩效周报 · {report['as_of']}" if detailed else "## 14:30 模拟绩效"]
    if report["windows"]:
        forward = report["forward"]
        lines.append(f"前向记录 {forward['days']}/60 日，{forward['status']}。")
        if "software_run" in report:
            update = report["change"]
            lines.append(f"软件运行 {report['software_run'][:12]} · 组合验证 {report['run_id'][:12]} · "
                         f"{update['reason']}，{'重新验证' if update['reset'] else '未重置'}。")
            for sid, info in report["strategies"].items():
                action = "重新验证" if info["change"]["reset"] else "未重置"
                lines.append(f"- {sid} · {info['validation_id'][:12]} · {info['days']}/60 日，"
                             f"{info['status']}，交接 {info['transition_days']} 日，{action}。")
        lines.extend([f"验证版本 {report['run_id'][:12]}，按有效观测日统计。净收益含浮盈亏，胜率只计已平仓交易。",
                      "", "|窗口|天数|净盈亏/元|净收益|最大回撤|胜率/笔数|利润因子|成本/元|均仓|持仓日|最长空仓|沪深300|超额/百分点|",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        names = {"all": "累计", "current": "本版本运行期", "week": "本周"}
        for label, view in report["windows"].items():
            m = view["total"]
            name = names.get(label, "近"+label+"日") + ("" if view["complete"] else "（不完整）")
            lines.append(f"|{name}|{m['days']}|{m['net_pnl']:+,.2f}|{m['return_pct']:+.2f}%|"
                         f"{m['max_drawdown_pct']:.2f}%|{_value(m['win_rate'],'%')}/{m['count']}|"
                         f"{_value(m['profit_factor'])}|{m['total_costs']:,.2f}|{m['avg_exposure_pct']:.2f}%|"
                         f"{m['held_days']}|{m['longest_flat']}|{_value(m['benchmark_pct'],'%')}|{_value(m['excess_pct'])}|")
        lines += ["", "沪深300价格指数与组合用相同起止点计算超额。无期前基准时从首个共同观测点起算。"
                  "本版本运行期含旧仓的市值变动，开仓归属见周报。"]
        if report["reference"]:
            lines.append(f"历史对照截至 {report['reference']['cutoff']}，仅供观察，不等同于盘中成交。")
        if detailed:
            for label, view in report["windows"].items():
                m = view["total"]
                lines += ["", f"## {names.get(label, '近'+label+'日')} · {view['start']} 至 {view['end']}",
                          f"扣费前 {m['gross_pnl']:+,.2f} 元，费用 {m['fees']:,.2f} 元，滑点 {m['slippage']:,.2f} 元。"
                          f"已实现 {m['realized_pnl']:+,.2f} 元，浮盈亏变化 {m['unrealized_change']:+,.2f} 元。",
                          f"基准起点 {m['benchmark_from'] or '缺失'}，同区间组合收益 {_value(m['matched_return_pct'],'%')}。"]
                for g in view["groups"].values():
                    note = "，小样本" if g["small_sample"] else ""
                    lines.append(f"- {g['strategy_id']} · {g['version']} · {g['run_id'][:12]}　"
                                 f"净贡献 {g['net_pnl']:+,.2f} 元，胜率 {_value(g['win_rate'],'%')}，"
                                 f"平仓 {g['count']} 笔，单笔净期望 {_value(g['expectancy'],' 元')}，"
                                 f"利润因子 {_value(g['profit_factor'])}，成本 {g['total_costs']:.2f} 元，"
                                 f"贡献曲线回撤 {g['max_drawdown_pct']:.2f}%，平均仓位 {g['avg_exposure_pct']:.2f}%，"
                                 f"持仓 {g['held_days']} 日，最长空仓 {g['longest_flat']} 日{note}")
        for label, delta in report["deviations"].items():
            lines.append(f"- 近 {label} 日相对历史日线的差异（百分点）　" +
                         "，".join(f"{LABELS[k]} {v:+.2f}" for k, v in delta.items()))
    if detailed:
        lines += ["", "## 统计提示（仅供复核）", *[f"- {msg}" for msg in report["warnings"]]]
    return "\n".join(lines) + "\n"
