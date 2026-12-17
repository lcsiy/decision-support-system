"""离线对照本地策略执行快照。只读行情，回放账本在临时目录，结论不控制交易。"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dss.kernel.config import config_hash
from dss.performance.identity import source_id
from dss.strategies.common import is_main_board

MANIFEST = "config/strategies.json"
# 确定的历史复核终点。日常新增数据不自动滚入反复使用的开发窗口。
END = "20261204"
INITIAL = 100_000.0


def check_pool(db, dates):
    """逐日核对在市主板，区分停牌、复牌状态矛盾和无解释缺失。"""
    pool = {s: (a or "", b or "99991231") for s, a, b in db.execute(
        "SELECT ts_code,list_date,delist_date FROM main.stock_basic") if is_main_board(s)}
    if not pool:
        raise ValueError("没有主板证券清单")
    suspension = {(d, s): flag for d, s, flag in db.execute(
        "SELECT trade_date,ts_code,suspend_type FROM main.suspend")}

    def by_day(table, condition):
        rows = db.execute(f"""SELECT trade_date,ts_code FROM main.{table}
            WHERE trade_date BETWEEN ? AND ? AND {condition} ORDER BY trade_date""", (dates[0], dates[-1]))
        for date, group in groupby(rows, key=lambda item: item[0]):
            yield date, {item[1] for item in group}

    daily = by_day("daily", "close>0 AND pre_close>0")
    basic = by_day("daily_basic", "1")
    warnings = []
    for day in dates:
        date, bars = next(daily, (None, set()))
        date_basic, sizes = next(basic, (None, set()))
        if date != day or date_basic != day:
            raise ValueError(f"{day} 交易日与截面不符")
        listed = {s for s, (start, end) in pool.items() if start <= day < end}
        missing = listed - (bars & sizes)
        for code in sorted(missing):
            flag = suspension.get((day, code))
            if flag == "R" and code not in bars:
                warnings.append((day, code))
            elif flag != "S" or code in bars:
                raise ValueError(f"{day} 主板日线或市值缺失 {code}")
    return warnings


def freeze_market(source, directory, end=END, train=120, test=60):
    """用一次 SQLite 读事务固定预热、股票池、行情和完整的市场状态。"""
    directory = Path(directory)
    target = directory/"warehouse"/"market.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise ValueError("行情临时目标必须为空")
    with closing(sqlite3.connect(target.as_uri(), uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS history", (source.resolve().as_uri()+"?mode=ro",))
        db.execute("BEGIN")
        # 与日常 sessions() 一致。旧日历表部分年份没有行，上证指数提供交易日补集。
        days = [r[0] for r in db.execute("""
            SELECT cal_date FROM history.trade_cal WHERE is_open=1 AND cal_date<=?
            UNION SELECT trade_date FROM history.index_daily WHERE ts_code='000001.SH' AND trade_date<=?
            ORDER BY 1 DESC LIMIT ?""", (end, end, train+test+60))][::-1]
        if len(days) != train+test+60 or days[-1] != end:
            raise ValueError("固定区间交易日历不完整")
        dates = days[60:]
        first = datetime.strptime(dates[0], "%Y%m%d")
        warmup = max(120, (first-datetime.strptime(days[0], "%Y%m%d")).days)
        start = (first-timedelta(days=warmup)).strftime("%Y%m%d")
        for table in ("daily", "stock_basic", "daily_basic", "stock_st", "suspend",
                      "trade_cal", "limit_list", "index_daily", "breadth"):
            where, params = "trade_date BETWEEN ? AND ?", (start, end)
            if table == "stock_basic":
                where, params = "1", ()
            elif table == "trade_cal":
                where, params = "cal_date<=?", (end,)
            elif table in ("index_daily", "breadth"):
                where, params = "trade_date<=?", (end,)
            db.execute(f"CREATE TABLE main.{table} AS SELECT * FROM history.{table} WHERE {where}", params)
        for table, condition in (("daily", "1"), ("daily_basic", "1"), ("breadth", "1"),
                                 ("index_daily", "ts_code='000001.SH'"),
                                 ("index_daily", "ts_code='000300.SH'")):
            have = {r[0] for r in db.execute(f"SELECT DISTINCT trade_date FROM main.{table} WHERE {condition}")}
            if not set(days) <= have:
                raise ValueError(f"{table} 行情缺少交易日")
        warmup_days = [r[0] for r in db.execute("""SELECT trade_date FROM main.index_daily
            WHERE ts_code='000001.SH' AND trade_date BETWEEN ? AND ? ORDER BY trade_date""", (start, end))]
        warning_rows = check_pool(db, warmup_days)
        db.commit()
    with target.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
        fingerprint = digest.hexdigest()
    return dict(market=fingerprint, cutoff=end, initial=INITIAL, warmup=warmup,
                resumed_without_quote=[list(row) for row in warning_rows],
                periods={"development": dates[:-test], "validation": dates[-test:]})


def evaluator_id():
    """评价实现改变后不沿用旧检验结果，避免缓存跳过新证据要求。"""
    paths = [Path("scripts")/name for name in ("validate_strategy.py", "validation_worker.py")]
    paths += [Path("dss/backtest")/name for name in ("gates.py", "validation.py")]
    paths += [p.relative_to(ROOT) for p in (ROOT/"dss/performance").glob("*.py")]
    return config_hash({p.as_posix(): hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths})


def worker(root, temp, dest, plan):
    instructions = temp/"plan.json"
    instructions.write_text(json.dumps(plan))
    env = dict(PATH=os.environ["PATH"], HOME=str(root), OPENBLAS_NUM_THREADS="1",
               TUSHARE_TOKEN="offline", TRADING_MODE="paper", OPENSPEC_TELEMETRY="0")
    subprocess.run([sys.executable, "-I", str(ROOT/"scripts/validation_worker.py"),
                    str(instructions), str(dest)], cwd=root, env=env, check=True)


def trial(root, manifest, temp, plan, directory, name):
    from dss.performance.trials import build_trial, save_json

    spec = {"code": source_id(root), "software": source_id(root, full=True), "manifest": json.loads((root/manifest).read_text()),
            "runner": hashlib.sha256((root/"scripts/replay_portfolio.py").read_bytes()).hexdigest(),
            "plan": plan}
    key = config_hash(spec)
    target = directory / "trials" / (key + ".json")
    if target.exists():
        cached = json.loads(target.read_text())
        if cached.get("spec") != spec:
            raise ValueError("试验记录与输入不符")
        print(f"复用同一试验 {key[:12]}", flush=True)
        return cached
    dest = temp / name
    worker(root, temp, dest, dict(plan, manifest=manifest))
    record = build_trial(dest, spec, temp/"warehouse/market.db")
    if "run_id" in record:
        from dss.performance.behavior import validation_identity
        from dss.performance.trace import daily_trace
        record["trace"] = {}
        for part, dates in plan["periods"].items():
            folder = dest/part/"actual"
            with closing(sqlite3.connect((folder/"ledger.db").as_uri()+"?mode=ro", uri=True)) as db:
                record["trace"].update(daily_trace(folder, dates, db))
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='performance_versions'").fetchone():
                    stored = db.execute("SELECT definition FROM performance_versions WHERE run_id=?",
                                        (record["run_id"],)).fetchone()
                    definition = json.loads(stored[0])
                    record["identity"] = definition.get("validation") or validation_identity(definition, root)
    save_json(target, record)
    return record


def verify(base, candidate, market, directory, manifests, revision):
    from dss.performance.trials import compare, family_summary, render_comparison, save_json

    with TemporaryDirectory(prefix="dss-portfolio-") as scratch:
        temp = Path(scratch)
        plan = freeze_market(market, temp)
        plan["protocol"] = "daily-120-60-v2"
        plan["evaluator"] = evaluator_id()
        if plan["resumed_without_quote"]:
            print("行情证据不完整，复牌记录缺少日线，仅作诊断", plan["resumed_without_quote"])
        for index, manifest in enumerate(manifests):
            original = manifest if (base/manifest).is_file() else MANIFEST
            before = trial(base, original, temp, plan, directory, f"old-{index}")
            after = trial(candidate, manifest, temp, plan, directory, f"new-{index}")
            from dss.performance.trace import compare_behavior
            behavior = compare_behavior(before, after)
            result = dict(behavior=behavior, plan=plan, before=before["run_id"], after=after["run_id"],
                          before_trial=config_hash(before["spec"]), after_trial=config_hash(after["spec"]),
                          manifest=manifest, revision=revision, comparison=compare(before, after),
                          family=family_summary(directory/"trials", after))
            dest = directory/"comparisons"/config_hash([result["before_trial"], result["after_trial"]])
            save_json(dest/"comparison.json", result)
            (dest/"comparison.md").write_text(render_comparison(result))
            if behavior["missed"]:
                raise ValueError(f"验证身份未覆盖交易变化，请修正规则依赖 {behavior['missed'][:5]}")
            reference = dict(validation=after["identity"], run_id=after["run_id"], cutoff=plan["periods"]["development"][-1],
                             validation_end=plan["cutoff"], created=after["created"],
                             market_gaps=plan["resumed_without_quote"],
                             registered_at=datetime.now().strftime("%Y%m%d%H%M%S"),
                             trial=result["after_trial"], windows=after["windows"])
            # 同一运行版本第一次登记后冻结，重复检查不能事后替换历史对照。
            path = directory/"references"/(after["run_id"]+".json")
            if not path.exists() or "registered_at" not in json.loads(path.read_text()):
                save_json(path, reference)
            print(f"历史绩效对照 {dest/'comparison.md'}")
            for part, rows in result["comparison"].items():
                for sid, pair in rows.items():
                    if pair["after"]:
                        metrics = pair["after"]
                        print(part, sid, "扣费后", metrics["net_pnl"], "变化",
                              pair["delta"].get("net_pnl", "新增"), "胜率", metrics["win_rate"],
                              "笔数", metrics["count"], "研究评价", metrics["evidence"]["status"])
            print("日线历史复核，独立样本外证据以日后 14:30 记录为准。评价只提示，不参与交易。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="检查器导出的基线源码")
    parser.add_argument("--market", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest", action="append", default=[])
    args = parser.parse_args()
    manifests = args.manifest or [MANIFEST]
    for name in manifests:
        path = Path(name)
        if len(path.parts) != 2 or not path.match("config/strategies*.json"):
            parser.error("只允许 config 下的策略清单")
    try:
        verify(args.baseline, ROOT, args.market, args.output, manifests, args.revision)
    except Exception as exc:
        from dss.performance.trials import save_json
        msg = f"绩效验证未完成，证据不足，不能判断改善。{exc}"
        save_json(args.output/"incomplete"/(uuid4().hex+".json"),
                  dict(created=datetime.now().isoformat(), code=source_id(ROOT),
                       manifests=manifests, revision=args.revision, reason=msg))
        sys.exit(msg)


if __name__ == "__main__":
    main()
