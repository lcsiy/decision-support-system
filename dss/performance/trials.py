"""研究记录和同口径对照。所有结论仅面向报告，策略注册表不读取试验结论。"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
import math
import sqlite3
from uuid import uuid4

from dss.backtest.gates import assess_evidence
from dss.backtest.validation import probability_of_backtest_overfitting, family_wise_bonferroni
from dss.kernel.config import config_hash
from dss.performance.metrics import ledger_trades, balances_match
from dss.performance.observations import observation, read_observations
from dss.performance.windows import period, rolling_report


def save_json(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    temp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)+"\n")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _old_points(conn, folder, dates, spec):
    """旧提交缺少观察表，使用其独立回放账本、当时的成交及每日原始报告。"""
    trades = ledger_trades(conn)
    by_day = defaultdict(list)
    for row in conn.execute("SELECT * FROM fills"):
        by_day[row["fill_time"][:10].replace("-", "")[:8]].append(row)
    versions = {m["strategy_id"]: m["version"] for m in spec["manifest"]["strategies"] if m["enabled"]}
    version_id = config_hash(spec)
    owners = {p: (versions.get(s, "unknown"), version_id)
              for p, s in conn.execute("SELECT position_id,strategy_id FROM positions")}
    for i, day in enumerate(dates):
        payload = json.loads((folder/f"platform_daily_{day}.json").read_text())
        payload.update(run_id=version_id, strategy_versions=versions)
        yield observation(payload, owners, trades, by_day[day], dates[i-1] if i else None)


def read_run(folder, dates, spec, suspensions):
    path = (folder/"ledger.db").resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='performance_sessions'").fetchone():
            rows = read_observations(db, dates[-1], "replay")
        else:
            rows = list(_old_points(db, folder, dates, spec))
        equities = dict(db.execute("SELECT snapshot_date,equity FROM equity_snapshots ORDER BY snapshot_date"))
        if [p["date"] for p in rows] != dates or list(equities) != dates:
            raise ValueError("回放与预定日期不一致")
        if len({p["run_id"] for p in rows}) != 1:
            raise ValueError("同一回放内运行版本发生变化")
        for p in rows:
            if p["blocked"]:
                # 停牌不删除交易日，也不能按昨收假设成交。只有独立停牌记录可解释缺价。
                raw = json.loads((folder/f"platform_daily_{p['date']}.json").read_text())
                stale = [item["ts_code"] for item in raw["open_positions"] if item.get("stale")]
                if (stale and raw["data_error"].startswith("持仓缺少报价")
                        and all((p["date"], s) in suspensions for s in stale)):
                    p["suspended"] = stale
                    p["blocked"] = False
            if (p["initial"] != spec["plan"]["initial"] or p["kind"] != "replay"
                    or p["blocked"] or not p["benchmark"]
                    or not balances_match(p["equity"], equities[p["date"]])):
                raise ValueError(f"{p['date']} 缺少有效回放或基准，或账户口径异常")
        return rows


def evaluate(rows, gaps=()):
    summary = period(rows)
    summary["suspended"] = {r["date"]: r["suspended"] for r in rows if r.get("suspended")}
    if not summary["complete"]:
        raise ValueError("缺少必要交易日")
    for metrics in [summary["total"], *summary["groups"].values()]:
        metrics["market_complete"] = not gaps
        # 成交集合保持不变，额外再扣一次实际双边费用与滑点。
        metrics["cost_stress_positive"] = metrics["double_cost_net"] > 0
        metrics["evidence"] = assess_evidence(metrics)
    return summary


def build_trial(dest, spec, market):
    fees = json.loads((dest/"fees.json").read_text())
    with closing(sqlite3.connect(market.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        suspensions = set(db.execute("SELECT trade_date,ts_code FROM suspend WHERE suspend_type='S'"))
    periods = {name: read_run(dest/name/"actual", days, spec, suspensions)
               for name, days in spec["plan"]["periods"].items()}
    history = periods["development"]
    run_id = history[0]["run_id"]
    if any(p["run_id"] != run_id for p in periods["validation"]):
        raise ValueError("开发与复核版本不一致")
    values = [history[0]["initial"]] + [p["equity"] for p in history]
    returns = [b/a-1 for a, b in zip(values, values[1:])]
    gaps = spec["plan"].get("resumed_without_quote", [])
    return dict(spec=spec, run_id=run_id, fees=fees, created=datetime.now().strftime("%Y%m%d"),
                development=evaluate(history, gaps), validation=evaluate(periods["validation"], gaps),
                history_returns=returns, windows=rolling_report(history)["windows"])


def family_summary(directory, trial):
    """只用开发期同一实验设计，已登记的失败方案也进入比较，重复验证不重复计数。"""
    family = []
    for path in sorted(directory.glob("*.json")):
        item = json.loads(path.read_text())
        if item["spec"]["plan"] == trial["spec"]["plan"] and item["fees"] == trial["fees"]:
            family.append((path.stem, item))
    values = [x["history_returns"] for _, x in family]
    pbo = probability_of_backtest_overfitting(values)
    # 按日净收益做单侧正态近似，仅作筛查。零方差、过短窗口没有显著性证据。
    p_values = []
    for sample in values:
        n = len(sample)
        avg = sum(sample)/n
        se = math.sqrt(sum((x-avg)**2 for x in sample)/(n*(n-1))) if n > 1 else 0.
        p_values.append(.5*math.erfc(avg/(se*math.sqrt(2))) if n >= 30 and se else 1.)
    adjusted = family_wise_bonferroni(p_values)
    return dict(count=len(family), pbo=pbo, trials=[
        dict(id=key, run_id=item["run_id"], p_value=p, corrected_significant=ok)
        for (key, item), (p, ok) in zip(family, adjusted)])


def compare(before, after):
    if before["spec"]["plan"] != after["spec"]["plan"] or before["fees"] != after["fees"]:
        raise ValueError("行情、日期、本金或费率不一致，无法比较")
    results = {}
    for name in ("development", "validation"):
        base = before[name]
        current = after[name]
        def series(view):
            return {"total": view["total"], **{v["strategy_id"]: v for v in view["groups"].values()}}
        old, new = series(base), series(current)
        rows = {}
        for sid in sorted(old.keys() | new.keys()):
            left, right = old.get(sid), new.get(sid)
            diffs = {}
            if left and right:
                for field in ("net_pnl", "return_pct", "win_rate", "count", "max_drawdown_pct",
                              "total_costs", "avg_exposure_pct", "held_days", "longest_flat",
                              "excess_pct", "profit_factor"):
                    if left[field] is not None and right[field] is not None:
                        diffs[field] = round(right[field]-left[field], 4)
            rows[sid] = dict(before=left, after=right, delta=diffs)
        results[name] = rows
    return results


def render_comparison(result):
    lines = ["# 策略优化验证", "",
             f"基线 {result['before'][:12]} → 受检版本 {result['after'][:12]}。"
             f"各段独立本金 {result['plan']['initial']:,.0f} 元，主板日线，采用各版本的实际风控。",
             "开发期与历史复核期独立回放。历史结果可能已被查看，不能替代新版本的 14:30 前向验证。"
             "压力值按原成交额外扣一次成本。子策略按账户本金计算贡献。",
             f"同口径已登记 {result['family']['count']} 次试验。校正统计仅使用开发期。"]
    if "behavior" in result:
        b = result["behavior"]
        lines.append(f"逐日行为核对 {b['days']} 日，差异 {len(b['differences'])} 日，"
                     f"组合验证身份{'变化' if b['reset'] else '延续'}。")
        lines.extend(f"- {day}　{', '.join(fields)}" for day, fields in b["differences"].items())
    if result["plan"].get("resumed_without_quote"):
        lines += ["", "**行情证据不完整**　以下复牌记录缺少日线，未补造报价，结果仅供诊断。",
                  *[f"- {d}　{s}" for d, s in result["plan"]["resumed_without_quote"]]]
    for name, label in (("development", "开发期"), ("validation", "历史复核期")):
        days = result["plan"]["periods"][name]
        lines.extend(["", f"## {label}　{days[0]} 至 {days[-1]}", "",
                      "|策略|版本|净盈亏/元|收益|胜率|平仓|回撤|成本/元|均仓|持仓日|最长空仓|双倍成本净额|",
                      "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        for sid, pair in result["comparison"][name].items():
            for key, version in (("before", "基线"), ("after", "受检")):
                m = pair[key]
                if m is None:
                    continue
                rate = "—" if m["win_rate"] is None else f"{m['win_rate']:.2f}%"
                lines.append(f"|{sid}|{version}|{m['net_pnl']:+,.2f}|{m['return_pct']:+.2f}%|{rate}|"
                             f"{m['count']}|{m['max_drawdown_pct']:.2f}%|{m['total_costs']:,.2f}|"
                             f"{m['avg_exposure_pct']:.2f}%|{m['held_days']}|{m['longest_flat']}|"
                             f"{m['double_cost_net']:+,.2f}|")
        pair = result["comparison"][name]["total"]
        e = pair["after"]["evidence"]
        m = pair["after"]
        benchmark = (f"同区间组合 {m['matched_return_pct']:+.2f}%，沪深300 {m['benchmark_pct']:+.2f}%，"
                     f"超额 {m['excess_pct']:+.2f} 个百分点（从 {m['benchmark_from']} 起算）。"
                     if m["benchmark_pct"] is not None else "缺少完整基准。")
        lines += ["", f"扣费净额变化 {pair['delta']['net_pnl']:+,.2f} 元。受检组合评价为{e['status']}。",
                  benchmark,
                  "未达标项目　" + ("，".join(e["failures"]) or "无"),
                  "缺少证据　" + ("，".join(e["missing"]) or "无")]
    return "\n".join(lines)+"\n"


def register_research(directory, name, settings, results):
    """保留手动研究的每个参数版本，包括未获选的方案，独立于自动对照的可比试验族。"""
    from dss.performance.identity import source_id
    entry = dict(code=source_id(), name=name, settings=settings, results=results,
                 scope="历史研究，未认证独立样本外")
    key = config_hash(entry)
    target = directory / "research" / (key+".json")
    if not target.exists():
        save_json(target, dict(entry, created=datetime.now().isoformat(timespec="seconds")))
    return key


def record_scenario(directory, name, window, replay, results):
    settings = dict(window=window, manifest=json.loads(replay.manifest_path.read_text()),
                    historical_fees=replay.historical_fees, observe_pause=replay.observe_pause,
                    sticky_pause=replay.sticky_pause, initial=100000)
    return register_research(directory, name, settings, results)
