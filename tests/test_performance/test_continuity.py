from copy import deepcopy
import json
import sqlite3

import pytest

from dss.kernel.config import config_hash
from dss.performance.behavior import validation_identity
from dss.performance.monitor import continuous_report, render
from dss.performance.observations import read_identities
from dss.performance.trace import compare_behavior
from tests.test_performance.test_windows import points


def settings():
    return dict(strategies=[dict(strategy_id=sid, class_path=f"dss.rules:{sid}", config={})
                            for sid in ("A", "B", "C")],
                enabled={"A": "1", "B": "1"}, risk="cooldown", initial=100000,
                fees={"rate": 1}, historical_fees=False, code="abc")


def test_active_dependencies_and_portfolio_only_changes(tmp_path):
    folder = tmp_path/"dss"
    folder.mkdir()
    rules = folder/"rules.py"
    base = """from .factors import score
class Base:
    def signal(self): return score()
class A(Base): stop = 3
class B: stop = 4
class C: stop = 5
"""
    rules.write_text(base)
    (folder/"factors.py").write_text("def score(): return 1")
    data = settings()
    def key():
        return validation_identity(data, tmp_path)
    original = key()
    data["code"] = "unrelated"
    data["strategies"][2]["config"]["new"] = 1
    rules.write_text('# 注释\n' + base.replace('stop = 5', 'stop = 6'))
    (folder/"minute_feed.py").write_text("interval = 42")
    assert key() == original
    data["strategies"][0]["config"]["capital_weight"] = .8
    data["strategies"][0]["config_digest"] = "new"
    assert key()["strategies"] == original["strategies"]
    assert key()["portfolio"] != original["portfolio"]
    (folder/"factors.py").write_text("def score(): return 2")
    assert key()["strategies"]["A"] != original["strategies"]["A"]
    assert key()["strategies"]["B"] == original["strategies"]["B"]
    data["strategies"][1]["config"]["cooldown_days"] = 10
    assert key()["strategies"]["B"] != original["strategies"]["B"]


def test_actual_platform_ignores_feed_and_disabled_strategy_but_tracks_active_rules(tmp_path):
    import shutil
    from dss.platform_cli import load_strategy_registry
    from dss.performance.behavior import ROOT
    from dss.performance.identity import identity
    from dss.ledger.fees import FeeModel

    registry, manifests, _ = load_strategy_registry()
    _, data = identity(manifests, registry, FeeModel(), 100000, None)
    shutil.copytree(ROOT/"dss", tmp_path/"dss", ignore=shutil.ignore_patterns("__pycache__"))
    feed = tmp_path/"dss/data_layer/minute_feed.py"
    feed.write_text("interval = 12")
    cli = tmp_path/"dss/platform_cli.py"
    cli.write_text(cli.read_text().replace("多策略平台每日决策参考", "今日持仓"))
    assert validation_identity(data, tmp_path) == data["validation"]
    data["fees"]["slippage_bps"] += 1
    update = validation_identity(data, tmp_path)
    assert update["portfolio"] != data["validation"]["portfolio"]
    assert update["strategies"] == data["validation"]["strategies"]
    data["fees"]["slippage_bps"] -= 1
    adapter = tmp_path/"dss/adapters/platform_market_data.py"
    adapter.write_text(adapter.read_text()+"\nclass PlatformMarketDataAdapter:\n    price = 2\n")
    assert validation_identity(data, tmp_path)["strategies"] != update["strategies"]


def _series():
    rows = points(65)
    mapping = {}
    for i, row in enumerate(rows):
        run = f"release{i}"
        row["run_id"] = run
        g = row["groups"].pop("alpha@a")
        row["groups"]["alpha@"+run] = dict(g, run_id=run)
        mapping[run] = dict(portfolio="same", strategies={"alpha": "rule"})
    return rows, mapping


def ref(run):
    return dict(run_id=run, cutoff="20241231", registered_at="20250101142900", windows={})


def test_frequent_releases_preserve_first_sixty_and_original_registration():
    rows, ids = _series()
    saved = deepcopy(rows)
    report = continuous_report(rows, rows[-1]["date"], ids, ref)
    for window in (report["forward"], report["strategies"]["alpha"]):
        assert window["days"] == 60 and window["end"] == rows[59]["date"]
        assert window["status"] == "已收集" and window["registration_run"] == "release0"
        assert window["metrics"]["net_pnl"] == -6000
    assert "未重置" in render(report) and rows == saved
    late = continuous_report(rows, rows[-1]["date"], ids, lambda run: ref("release1"))
    assert not late["forward"]["registered_before_start"]
    assert late["strategies"]["alpha"]["out_of_sample_positive"] is None
    assert continuous_report(rows, rows[2]["date"], ids, ref)["forward"]["days"] == 3


def test_only_affected_period_resets_and_unknown_owners_are_not_merged():
    rows, ids = _series()
    ids["release64"]["portfolio"] = "next"
    row = rows[-1]
    g = next(iter(row["groups"].values()))
    row["groups"]["alpha@release63"] = dict(g, run_id="release63", net_pnl=-70, orders=1)
    g["net_pnl"] += 70
    report = continuous_report(rows, row["date"], ids, ref)
    assert report["forward"]["days"] == 0 and report["change"]["reset"]
    assert report["strategies"]["alpha"]["days"] == 60
    ids["release64"]["strategies"]["alpha"] = "changed"
    assert continuous_report(rows, row["date"], ids, ref)["strategies"]["alpha"]["days"] == 0
    row["groups"]["alpha@unknown"] = dict(g, run_id="unknown", net_pnl=0, realized=0, orders=1)
    assert continuous_report(rows, row["date"], ids, ref)["forward"]["mixed"]


def test_legacy_link_requires_original_registration(tmp_path):
    definition = {"code": "v1", "fees": 8}
    run = config_hash(definition)
    reference = ref(run)
    ids = dict(portfolio=config_hash({}), components={}, strategies={"alpha": "rule"})
    with sqlite3.connect(":memory:") as db:
        db.execute("create table performance_versions(run_id,definition,first_date)")
        db.execute("insert into performance_versions values (?,?,?)", (run, json.dumps(definition), "20250102"))
        (tmp_path/"references").mkdir()
        path = tmp_path/"references"/(run+".json")
        path.write_text(json.dumps(reference))
        proof = dict(settings=config_hash({"fees": 8}), trace="verified", validation=ids,
                     runs={run:dict(reference=config_hash(reference), trace="verified")})
        (tmp_path/"continuity.json").write_text(json.dumps(proof))
        assert not read_identities(db, "20250101", tmp_path)
        assert read_identities(db, "20250102", tmp_path) == {run: ids}
        path.write_text("{}")
        assert not read_identities(db, "20250102", tmp_path)


@pytest.mark.parametrize("field", ["signals", "failures", "fills", "open_positions", "account"])
def test_behavior_diff_even_if_returns_match(field):
    base = dict(identity=dict(portfolio="a"), trace={"20250102": {field: "before"}})
    candidate = deepcopy(base)
    candidate["trace"]["20250102"][field] = "after"
    assert compare_behavior(base, candidate)["missed"] == ["20250102"]
    candidate["identity"]["portfolio"] = "b"
    assert not compare_behavior(base, candidate)["missed"]
    candidate["trace"] = base["trace"]
    assert compare_behavior(base, candidate)["reset"]


def test_trial_preserves_validation_metrics_with_version_and_trace(tmp_path, monkeypatch):
    from scripts import validate_strategy
    from dss.performance import trials, trace

    (tmp_path/"config").mkdir()
    (tmp_path/"config/strategies.json").write_text("{}")
    (tmp_path/"scripts").mkdir()
    (tmp_path/"scripts/replay_portfolio.py").write_text("")
    ids = dict(portfolio="p", strategies={"A": "s"})
    def worker(root, temp, dest, plan):
        folder = dest/"validation"/"actual"
        folder.mkdir(parents=True)
        with sqlite3.connect(folder/"ledger.db") as db:
            db.execute("create table performance_versions(run_id,definition)")
            db.execute("insert into performance_versions values (?,?)", ("x", json.dumps(dict(validation=ids))))
            db.execute("create table fills(fill_time,ts_code,strategy_id,side,fill_qty,fill_price,fees,slippage)")
        (folder/"platform_daily_20250102.json").write_text(json.dumps(dict.fromkeys(trace.FIELDS, [])))

    monkeypatch.setattr(validate_strategy, "worker", worker)
    monkeypatch.setattr(trials, "build_trial", lambda *a: dict(run_id="x", validation={"total": {"count": 2}}))
    trial = validate_strategy.trial(tmp_path, "config/strategies.json", tmp_path,
                                    {"periods": {"validation": ["20250102"]}}, tmp_path, "trial")
    assert trial["validation"]["total"]["count"] == 2
    assert trial["identity"] == ids and "fills" in trial["trace"]["20250102"]


def test_two_strategies_reset_independently_and_keep_prior_equity():
    rows, ids = _series()
    for row in rows:
        run = row["run_id"]
        ids[run]["strategies"]["beta"] = "beta"
        from dss.performance.observations import empty_group
        row["groups"]["beta@"+run] = dict(empty_group("beta", "1", run), net_pnl=0.)
    ids["release64"].update(portfolio="next", strategies={"alpha": "new-alpha", "beta": "beta"})
    row = rows[-1]
    row["groups"]["alpha@release64"].update(net_pnl=-100, realized=-100)
    row["groups"]["alpha@release63"] = dict(empty_group("alpha", "1", "release63"),
                                             realized=-6400, net_pnl=-6400)
    report = continuous_report(rows, row["date"], ids, ref)
    assert report["forward"]["days"] == report["strategies"]["alpha"]["days"] == 1
    assert report["strategies"]["alpha"]["metrics"]["net_pnl"] == -100
    assert report["strategies"]["beta"]["days"] == 60
    assert report["strategies"]["beta"]["metrics"]["net_pnl"] == 0


def test_registration_and_strategy_files_survive_maintenance_and_old_reports(tmp_path):
    from scripts.generate_ops_report import performance_report

    rows, ids = _series()
    (tmp_path/"references").mkdir()
    (tmp_path/"references/release0.json").write_text(json.dumps(ref("release0")))
    for i in (64, 2):
        performance_report(rows, rows[i]["date"], tmp_path/"reports", tmp_path, ids)
    for name in ("forward/same", "strategy_forward/rule"):
        item = json.loads((tmp_path/name/(rows[0]["date"]+".json")).read_text())
        assert item["days"] == 60 and item["registration_run"] == "release0"


def test_annual_evidence_uses_only_matching_portfolio(tmp_path, monkeypatch):
    from scripts import walk_forward_report as annual
    monkeypatch.setattr(annual, "_PROJECT_ROOT", tmp_path)
    root = tmp_path/"data/validation/references"
    root.mkdir(parents=True)
    run = "b"*64
    key = config_hash({"risk": "cooldown"})
    reference = dict(run_id=run, validation=dict(components={"risk": "cooldown"}, portfolio=key))
    path = root/(run+".json")
    path.write_text(json.dumps(reference))
    assert annual.portfolio_id(run) == key
    reference["validation"]["components"]["risk"] = "other"
    path.write_text(json.dumps(reference))
    assert annual.portfolio_id(run) is None


def test_legacy_baseline_before_risk_multiplier_and_version_table(tmp_path):
    from dss.performance.trace import FIELDS, daily_trace
    day = "20250102"
    payload = {field: [] for field in FIELDS if field != "risk_multiplier"}
    (tmp_path/f"platform_daily_{day}.json").write_text(json.dumps(payload))
    with sqlite3.connect(":memory:") as db:
        db.execute("create table fills(fill_time,ts_code,strategy_id,side,fill_qty,fill_price,fees,slippage)")
        legacy = daily_trace(tmp_path, [day], db)
        db.execute("create table performance_versions(run_id)")
        with pytest.raises(KeyError):
            daily_trace(tmp_path, [day], db)
        payload["risk_multiplier"] = 1.0
        (tmp_path/f"platform_daily_{day}.json").write_text(json.dumps(payload))
        current = daily_trace(tmp_path, [day], db)
    result = compare_behavior({"trace": legacy}, {"identity": {"portfolio": "new"}, "trace": current})
    assert result["reset"] and result["differences"] == {day: ["risk_multiplier"]}
    assert not result["missed"]


def test_registered_portfolio_key_round_trip_to_yearly_report(tmp_path, monkeypatch):
    from scripts import walk_forward_report as annual
    from scripts.generate_ops_report import performance_report
    monkeypatch.setattr(annual, "_PROJECT_ROOT", tmp_path)
    root = tmp_path/"data/validation"
    (root/"references").mkdir(parents=True)
    rows, _ = _series()
    release = "c"*64
    key = config_hash({"risk": "cooldown"})
    ids = {release: dict(portfolio=key, components={"risk": "cooldown"}, strategies={"alpha": "rule"})}
    for row in rows:
        row["run_id"] = release
        for group in row["groups"].values():
            group["run_id"] = release
    (root/"references"/(release+".json")).write_text(json.dumps(dict(ref(release), validation=ids[release])))
    result = performance_report(rows, rows[-1]["date"], tmp_path/"reports", root, ids)
    assert result["forward"]["out_of_sample_positive"] is False
    assert annual.forward_evidence(annual.portfolio_id(release), 2024) is False
    assert annual.forward_evidence(release, 2024) is None
