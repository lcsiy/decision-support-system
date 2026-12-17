"""只存每日决策时可见的绩效输入，不在后续复盘时读取未来平仓状态。"""
from datetime import datetime, timezone, timedelta
import json
from math import isfinite

from dss.performance.metrics import balances_match, ledger_trades


def sample_kind(payload):
    kind = payload["run_kind"]
    if kind != "intraday":
        return kind
    if payload["blocked_by_data"]:
        return "blocked"
    try:
        when = datetime.fromisoformat(payload["data_as_of"])
        if when.tzinfo is not None:
            when = when.astimezone(timezone(timedelta(hours=8)))
    except (ValueError, TypeError):
        return "off_slot"
    return ("paper_1430" if when.strftime("%Y%m%d%H%M") == payload["trade_date"] + "1430"
            else "off_slot")


def group_key(sid, run_id):
    return f"{sid}@{run_id}"


def empty_group(sid, version, run_id):
    return dict(strategy_id=sid, version=version, run_id=run_id, realized=0., floating=0.,
                exposure=0., fees=0., slippage=0., trades=[], orders=0)


def observation(payload, owners, closed, fills, previous_day):
    """按开仓版本计算累计损益。费用按发生日，胜率和单笔净期望按退出日。"""
    day, run_id = payload["trade_date"], payload["run_id"]
    groups = {group_key(sid, run_id): empty_group(sid, version, run_id)
              for sid, version in payload["strategy_versions"].items()}

    def group(item):
        sid = item["strategy_id"]
        version, owner = owners.get(item["position_id"], ("unknown", "unknown"))
        key = group_key(sid, owner)
        if key not in groups:
            groups[key] = empty_group(sid, version, owner)
        return groups[key]

    for t in closed:
        if t["exit_date"] <= day:
            g = group(t)
            g["realized"] += t["net_pnl"]
            if t["exit_date"] == day:
                g["trades"].append([t["net_pnl"], t["pnl_pct"]])
    for p in payload["open_positions"]:
        g = group(p)
        g["floating"] += p["net_pnl"]
        g["exposure"] += p["qty"] * p["mark_price"] + p.get("adjustment_pnl", 0.)
    for f in fills:
        g = group(f)
        g["fees"] += f["fees"]
        g["slippage"] += f["slippage"]
        g["orders"] += 1
    for g in groups.values():
        for field in ("realized", "floating", "exposure", "fees", "slippage"):
            g[field] = round(g[field], 2)
        g["net_pnl"] = round(g["realized"] + g["floating"], 2)
    account = payload["account"]
    initial = payload["initial_equity"]
    benchmark = payload["regime"].get("benchmark_close")
    if not benchmark or not isfinite(benchmark) or benchmark <= 0:
        benchmark = None
    if not balances_match(initial + sum(g["net_pnl"] for g in groups.values()), account["equity"]):
        raise ValueError("买入版本损益与账户权益不符")
    if not balances_match(account["cash"] + sum(g["exposure"] for g in groups.values()), account["equity"]):
        raise ValueError("买入版本市值与账户权益不符")
    return dict(date=day, previous_day=previous_day, run_id=run_id, initial=initial,
                as_of=payload["data_as_of"], kind=sample_kind(payload), equity=account["equity"],
                benchmark=benchmark, groups=groups, blocked=payload["blocked_by_data"])


def record_observation(conn, payload, sessions):
    owners = {}
    for pid, version, rule in conn.execute("SELECT position_id,strategy_version,rule_version FROM positions"):
        if version and rule and rule.startswith("run:"):
            owners[pid] = (version, rule[4:])
    day = payload["trade_date"]
    fills = conn.execute("""SELECT position_id,strategy_id,fees,slippage FROM fills
        WHERE replace(substr(fill_time,1,10),'-','')=? AND strategy_id!='swing-legacy'""", (day,))
    point = observation(payload, owners, ledger_trades(conn), fills,
                        max((d for d in sessions if d < day), default=None))
    if point["kind"] == "paper_1430":
        # 盘后补单、非目标时间执行或历史迁入可能改变账本。若期间新增成交未被
        # 本次与此前的盘中观察覆盖，保留净值但不得判为完整的前向窗口。
        row = conn.execute("""SELECT payload FROM performance_sessions
            WHERE kind='paper_1430' AND trade_date<? ORDER BY trade_date DESC LIMIT 1""", (day,)).fetchone()
        previous_count = json.loads(row[0]).get("fill_count") if row else 0
        point["fill_count"] = conn.execute(
            "SELECT count(*) FROM fills WHERE strategy_id!='swing-legacy'").fetchone()[0]
        observed = sum(g["orders"] for g in point["groups"].values())
        point["outside_session"] = (previous_count is None or previous_count + observed != point["fill_count"])
    conn.execute("""INSERT OR IGNORE INTO performance_sessions
        (trade_date,kind,run_id,payload) VALUES (?,?,?,?)""",
                 (day, point["kind"], point["run_id"], json.dumps(point, allow_nan=False)))


def read_observations(conn, end, kind="paper_1430"):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='performance_sessions'").fetchone():
        return []
    return [json.loads(row[0]) for row in conn.execute(
        "SELECT payload FROM performance_sessions WHERE kind=? AND trade_date<=? ORDER BY trade_date",
        (kind, end))]


def read_identities(conn, end, validation_dir):
    """原始账本只读。旧记录仅接受核验过的精确版本与事前登记组合。"""
    from dss.kernel.config import config_hash

    identities = {}
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='performance_versions'").fetchone():
        return identities
    path = validation_dir / "continuity.json"
    legacy = json.loads(path.read_text()) if path.exists() else {}
    for run, raw in conn.execute("SELECT run_id,definition FROM performance_versions WHERE first_date<=?", (end,)):
        definition = json.loads(raw)
        if config_hash(definition) != run:
            continue
        if "validation" in definition:
            identities[run] = definition["validation"]
            continue
        proof = legacy.get("runs", {}).get(run)
        if not proof:
            continue
        ref = validation_dir/"references"/(run+".json")
        if (ref.is_file() and config_hash(json.loads(ref.read_text())) == proof["reference"]
                and proof["trace"] == legacy["trace"] and legacy["trace"]
                and config_hash({k: v for k, v in definition.items() if k != "code"}) == legacy["settings"]
                and config_hash(legacy["validation"]["components"]) == legacy["validation"]["portfolio"]):
            identities[run] = legacy["validation"]
    return identities
