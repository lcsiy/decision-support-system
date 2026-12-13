"""从回放账本按真实成交数量、双边成本和期末标价统计，兼容 v13 初版。"""
import argparse
import csv
import json
import sqlite3
import sys
from statistics import median
from itertools import groupby
from contextlib import closing
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dss.performance.metrics import balances_match, position_factors, adjustment_value


def summarize(run, group, capital, results, daily, positions):
    with closing(sqlite3.connect((run / "ledger.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        factors = position_factors(db)
        rows = list(db.execute("SELECT * FROM equity_snapshots ORDER BY snapshot_date"))
        trades = list(db.execute("""
            SELECT p.*,sum(f.fees+f.slippage) costs FROM positions p JOIN fills f USING(position_id)
            WHERE p.legacy=0 GROUP BY p.position_id ORDER BY p.entry_date,p.position_id
        """))
    if not rows:
        raise ValueError(f"{group} 缺少净值，无法对账")
    days = [r["snapshot_date"] for r in rows]
    peak, drawdown, max_count = capital, 0., 0
    period = days[0] + "-" + days[-1]
    pause, weights, active = "", [], []
    by_strategy = {}
    for r in rows:
        date = r["snapshot_date"]
        payload = json.loads((run / f"platform_daily_{date}.json").read_text())
        for sid in payload["enabled_strategies"]:
            by_strategy.setdefault(sid, [])
        if payload.get("risk_pause") and not pause:
            pause = date
        count = len(payload["open_positions"])
        max_count = max(count, max_count)
        active.append(count > 0)
        if not balances_match(r["cash"] + r["gross_exposure"], r["equity"]):
            raise ValueError(f"{group} {date} 现金与持仓市值对账失败")
        weight = r["gross_exposure"] / r["equity"]
        weights.append(weight)
        peak = max(peak, r["equity"])
        drawdown = min(drawdown, r["equity"] / peak - 1)
        daily.append(dict(period=period, scenario=group, date=date, equity=r["equity"],
                          cash=r["cash"], exposure_pct=round(weight*100, 4), holdings=count,
                          orders=len(payload["buys"])+len(payload["sells"]),
                          paused=bool(payload.get("risk_pause")) and not (payload.get("risk_observation_only") or group == "observe")))
    marks = {p["position_id"]: p["mark_price"] for p in payload["open_positions"]}
    for p in trades:
        price = p["exit_price"] if p["exit_date"] else marks[p["position_id"]]
        adjustment = adjustment_value(factors.get(p["position_id"], 1), p["quantity"], price)
        pnl = round((price - p["entry_price"]) * p["quantity"] - p["costs"] + adjustment, 2)
        item = dict(period=period, scenario=group, strategy=p["strategy_id"], code=p["ts_code"],
                    entry=p["entry_date"], exit=p["exit_date"], quantity=p["quantity"],
                    entry_price=p["entry_price"], exit_or_mark=price, costs=round(p["costs"], 2),
                    net_pnl=pnl, adjustment_pnl=adjustment, sessions=days.index(p["exit_date"] or days[-1])-days.index(p["entry_date"]))
        positions.append(item)
        by_strategy.setdefault(p["strategy_id"], []).append(item)
    combined = sum(by_strategy.values(), [])
    if not balances_match(sum(t["net_pnl"] for t in combined) + capital, rows[-1]["equity"]):
        raise ValueError(f"{group} {period} 交易盈亏与期末净值对账失败")
    for sid, items in [("total", combined), *by_strategy.items()]:
        net = sum(t["net_pnl"] for t in items)
        closed = [t["net_pnl"] for t in items if t["exit"]]
        wins = [x for x in closed if x > 0]
        loss = -sum(x for x in closed if x < 0)
        total = sid == "total"
        costs = sum(t["costs"] for t in items)
        amounts = [t["quantity"] * t["entry_price"] for t in items]
        realized = [t for t in items if t["exit"]]
        closed_amount = sum(t["quantity"] * t["entry_price"] for t in realized)
        longest_flat = max((len(list(group)) for held, group in groupby(active) if not held), default=0)
        results.append(dict(period=period, scenario=group, strategy=sid, days=len(days),
                            net_pnl=round(net, 2), contribution_pct=round(net / capital * 100, 4),
                            closed_pnl=round(sum(closed), 2), open_pnl=round(net-sum(closed), 2),
                            closed=len(closed), wins=len(wins), open=len(items)-len(closed),
                            win_pct=round(100*len(wins)/len(closed), 2) if closed else None,
                            profit_factor=round(sum(wins)/loss, 4) if loss else None,
                            total_costs=round(costs, 2),
                            gross_pnl=round(net + costs, 2),
                            double_cost_net=round(net - costs, 2),
                            median_order=round(median(amounts), 2) if amounts else None,
                            closed_cost_pct=round(100*sum(t["costs"] for t in realized)/closed_amount, 4)
                            if closed_amount else None,
                            mean_hold=round(sum(t["sessions"] for t in realized)/len(realized), 2) if realized else None,
                            held_days=sum(active) if total else None,
                            longest_flat=longest_flat if total else None,
                            max_drawdown_pct=round(drawdown*100, 4) if total else None,
                            avg_exposure_pct=round(sum(weights)/len(weights)*100, 4) if total else None,
                            max_positions=max_count if total else None, first_trigger=pause if total else None))


def write_results(out, output):
    out.mkdir(exist_ok=True, parents=True)
    for name, entries in zip(("summary", "daily", "positions"), output):
        with (out / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as file:
            if entries:
                writer = csv.DictWriter(file, fieldnames=list(entries[0]))
                writer.writeheader()
                writer.writerows(entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--before", nargs=2, type=Path, help="旧版两个独立回放目录，按年份升序")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--capital", default=100000, type=float)
    args = parser.parse_args()
    output = ([], [], [])
    for i, start in enumerate(("20250101", "20260901")):
        if args.before:
            summarize(args.before[i], "before", args.capital, *output)
        for scenario in ("fixed", "observe"):
            summarize(args.root / start / scenario, scenario, args.capital, *output)
    write_results(args.out, output)
