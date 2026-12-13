import json
from pathlib import Path
import sqlite3

import pytest

from scripts import local_review, validate_strategy
from tests.test_governance.test_local_review import repo


def test_staged_performance_uses_head_and_index_only(repo, tmp_path_factory, monkeypatch):
    path = repo/"dss/strategies/alpha.py"
    path.parent.mkdir(parents=True)
    path.write_text("baseline")
    local_review.git("add", ".")
    local_review.git("-c", "user.name=test", "-c", "user.email=test@localhost",
                     "commit", "-qm", "baseline")
    path.write_text("candidate")
    local_review.git("add", ".")
    path.write_text("uncommitted")
    dest = tmp_path_factory.mktemp("snap")
    local_review.snapshot(dest, staged=True)
    calls = []

    def validate(args, **kwargs):
        baseline = Path(args[args.index("--baseline")+1])
        assert (baseline/"dss/strategies/alpha.py").read_text() == "baseline"
        assert (kwargs["cwd"]/"dss/strategies/alpha.py").read_text() == "candidate"
        assert "GIT_DIR" not in kwargs["env"] and "TUSHARE_TOKEN" not in kwargs["env"]
        calls.append(args)

    local_review.verify_changes(dest, {Path("README.md")}, run=validate)
    assert not calls
    assert local_review.verify_changes(dest, {Path("dss/strategies/alpha.py")}, run=validate) is False
    (repo/"data/warehouse").mkdir(parents=True)
    (repo/"data/warehouse/market.db").touch()
    local_review.verify_changes(dest, {Path("dss/strategies/alpha.py")}, run=validate)
    assert len(calls) == 1 and "--manifest" in calls[0]


def test_market_missing_does_not_create_source(tmp_path):
    source = tmp_path/"missing.db"
    with pytest.raises(sqlite3.OperationalError):
        validate_strategy.freeze_market(source, tmp_path/"temp")
    assert not source.exists()


def test_caching_requires_same_data_and_parameters(tmp_path, monkeypatch):
    from dss.performance import trials
    config = tmp_path/"config"
    config.mkdir()
    manifest = config/"strategies.json"
    manifest.write_text("{}")
    (tmp_path/"scripts").mkdir()
    (tmp_path/"scripts/replay_portfolio.py").write_text("pass")
    calls = []
    monkeypatch.setattr(validate_strategy, "worker", lambda *args: calls.append(args))
    monkeypatch.setattr(trials, "build_trial", lambda dest, spec, market: {"spec": spec})
    def trial(day):
        return validate_strategy.trial(tmp_path, "config/strategies.json", tmp_path, {"day": day}, tmp_path, "t")
    assert trial(1) == trial(1)
    trial(2)
    manifest.write_text(json.dumps(dict(stop=.1)))
    trial(2)
    assert len(calls) == 3


def test_validate_each_listed_symbol_before_replay():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE stock_basic(ts_code TEXT, list_date TEXT, delist_date TEXT);
        INSERT INTO stock_basic VALUES ('000001.SZ','19900101',NULL), ('000002.SZ','20260101',NULL),
                                       ('000003.SZ','20261215',NULL), ('600001.SH','20200101','20261214');
        CREATE TABLE daily(trade_date TEXT, ts_code TEXT, close REAL, pre_close REAL);
        INSERT INTO daily VALUES ('20261214','000001.SZ',10,9);
        CREATE TABLE daily_basic AS SELECT * FROM daily;
        CREATE TABLE suspend(trade_date TEXT, ts_code TEXT, suspend_type TEXT);
    """)
    with pytest.raises(ValueError, match="000002.SZ"):
        validate_strategy.check_pool(db, ["20261214"])
    db.execute("INSERT INTO suspend VALUES ('20261214','000002.SZ','S')")
    assert not validate_strategy.check_pool(db, ["20261214"])
    db.execute("UPDATE suspend SET suspend_type='R'")
    assert validate_strategy.check_pool(db, ["20261214"]) == [("20261214", "000002.SZ")]
    db.close()


def test_old_ledger_keeps_iso_timestamp_fees(tmp_path):
    from dss.performance.trials import _old_points
    from dss.ledger.db import init_db
    from dss.ledger.execution import open_position, create_order, record_fill
    db = init_db(tmp_path/"ledger.db")
    try:
        key = open_position(db, "000001.SZ", "20261204", 10, 100, strategy_id="alpha")
        order = create_order(db, "000001.SZ", "buy", 10, 100, position_id=key, strategy_id="alpha")
        record_fill(db, order, 10, 100, fees=5., slippage=1., fill_time="2026-12-04T14:30:00")
        spec = {"manifest": {"strategies": [dict(strategy_id="alpha", enabled=True, version="1")]}}
        raw = dict(trade_date="20261204", run_kind="replay", blocked_by_data=False, data_as_of="20261204",
                   open_positions=[dict(position_id=key, strategy_id="alpha", qty=100, mark_price=10, net_pnl=-6)],
                   initial_equity=100000, account=dict(cash=98994, equity=99994), regime={})
        (tmp_path/"platform_daily_20261204.json").write_text(json.dumps(raw))
        point = next(_old_points(db, tmp_path, ["20261204"], spec))
        group = next(iter(point["groups"].values()))
        assert group["fees"] == 5 and group["slippage"] == 1 and group["orders"] == 1
    finally:
        db.close()
