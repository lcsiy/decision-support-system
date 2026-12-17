"""回放逐日核对。保留行为字段摘要，忽略生成时间和审计版本。"""
from collections import defaultdict
import json

from dss.kernel.config import config_hash

FIELDS = ("signals", "failures", "buys", "sells", "open_positions", "account",
          "risk_pause", "risk_multiplier", "blocked_by_data", "sleeve_budgets")


def daily_trace(folder, dates, conn):
    fills = defaultdict(list)
    for row in conn.execute("""SELECT fill_time,ts_code,strategy_id,side,fill_qty,fill_price,
                               fees,slippage FROM fills ORDER BY rowid"""):
        fills[row[0][:10].replace("-", "")].append(tuple(row[1:]))
    legacy = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='performance_versions'").fetchone()
    trace = {}
    for day in dates:
        raw = json.loads((folder/f"platform_daily_{day}.json").read_text())
        # 旧基线没有风险倍率。保留为缺失字段以报告差异，不假设倍率等于 1。
        trace[day] = {k: config_hash(raw[k]) for k in FIELDS
                      if not (legacy and k == "risk_multiplier" and k not in raw)}
        trace[day]["fills"] = config_hash(fills[day])
    return trace


def differences(before, after):
    result = {}
    for day in sorted(before.keys() | after.keys()):
        a, b = before.get(day, {}), after.get(day, {})
        fields = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        if fields:
            result[day] = fields
    return result


def compare_behavior(before, after):
    old = before.get("identity", {})
    new = after["identity"]
    reset = new["portfolio"] != old.get("portfolio")
    changes = differences(before["trace"], after["trace"])
    return dict(days=len(after["trace"]), differences=changes, reset=reset,
                before=old, after=new, missed=[] if reset else list(changes))
