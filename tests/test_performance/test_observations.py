from dataclasses import replace
from datetime import datetime
import json
import sqlite3

import pytest

from dss import platform_cli
from dss.ledger.fees import FeeModel
from tests.test_application.test_platform_p0 import run, _make_snapshots


@pytest.fixture
def paper(tmp_path, monkeypatch):
    class Clock(datetime):
        day = 7

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, cls.day, 14, 30, 7)

    monkeypatch.setattr(platform_cli, "datetime", Clock)
    monkeypatch.setattr(platform_cli.Config, "AUDIT_DIR", tmp_path)
    monkeypatch.setattr(platform_cli.Config, "KILL_SWITCH_FILE", tmp_path/"kill")
    snaps = {d: replace(s, is_intraday=True, source="realtime",
                        index_state={**s.index_state, "benchmark_close": 4000.})
             for d, s in _make_snapshots().items()}
    return Clock, snaps


def test_versions_freeze_entry_and_preserve_first_valid_1430(tmp_path, paper):
    clock, snaps = paper
    first = run(tmp_path, snaps)
    run(tmp_path, snaps)
    run(tmp_path, snaps, dry_run=True)
    assert first["buys"]
    snaps["20261207"] = replace(snaps["20261207"], is_intraday=False, as_of="2026-12-07T15:30:00")
    run(tmp_path, snaps)
    clock.day = 8
    second = run(tmp_path, snaps, "20261208", fee_model=FeeModel(slippage_bps=6))
    assert second["sells"]
    assert first["config_hash"] == second["config_hash"]
    assert first["run_id"] != second["run_id"]
    with sqlite3.connect(tmp_path / "account.db") as db:
        points = [json.loads(x[0]) for x in db.execute(
            "SELECT payload FROM performance_sessions WHERE kind='paper_1430' ORDER BY trade_date")]
        assert len(points) == 2
        assert points[0]["as_of"].endswith("14:30:00")
        assert db.execute("SELECT count(*) FROM performance_versions").fetchone()[0] == 2
        assert not db.execute("SELECT 1 FROM positions WHERE strategy_version IS NULL").fetchone()
        group = next(g for g in points[-1]["groups"].values() if g["trades"])
        assert group["run_id"] == first["run_id"] != points[-1]["run_id"]
        assert sum(g["net_pnl"] for g in points[-1]["groups"].values()) == pytest.approx(
            points[-1]["equity"] - 100000, abs=.02)


def test_no_retroactive_paper_samples(tmp_path, paper):
    clock, snaps = paper
    run(tmp_path, snaps, "20261208")
    with sqlite3.connect(tmp_path / "account.db") as db:
        assert db.execute("SELECT kind FROM performance_sessions").fetchall() == [("backfill",)]


def test_ops_date_boundaries_and_weekly_updates(tmp_path, paper, monkeypatch):
    from scripts import generate_ops_report as ops
    import sys
    clock, snaps = paper
    one = run(tmp_path, snaps)
    clock.day = 8
    two = run(tmp_path, snaps, "20261208")
    monkeypatch.setattr(ops.Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ops.Config, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(ops.Config, "DB_PATH", tmp_path/"account.db")
    monkeypatch.setattr(ops.Config, "MINUTE_DATA_DIR", tmp_path/"minutes")
    monkeypatch.setattr(ops.Config, "TRADING_MODE", "paper")
    for day in ("20261208", "20261207"):
        monkeypatch.setattr(sys, "argv", ["ops", "--date", day])
        assert ops.main() == 0
    day1 = json.loads((tmp_path/"performance_20261207.json").read_text())
    assert day1["windows"]["all"]["total"]["count"] == 0
    assert day1["windows"]["all"]["total"]["net_pnl"] == pytest.approx(one["account"]["equity"]-100000)
    assert "000002.SZ" in (tmp_path/"ops_report_20261207.md").read_text()
    assert (tmp_path/"performance_weekly_2026-W50.md").read_text().startswith("# 模拟绩效周报 · 20261208")
    assert "沪深300" in (tmp_path/"ops_report_20261207.md").read_text()
    assert "样本" in (tmp_path/"ops_report_20261207.md").read_text()
    assert "胜率 —" in (tmp_path/"ops_report_20261207.md").read_text()
    assert "胜率 —" in one["markdown"]
    assert two["sells"]


def test_observation_error_never_cancels_paper_order(tmp_path, paper, monkeypatch):
    def unavailable(*args):
        raise ValueError("缺少评价依据")
    monkeypatch.setattr(platform_cli, "record_observation", unavailable)
    result = run(tmp_path, paper[1])
    assert result["performance_error"] and result["buys"] and result["persisted"]
    with sqlite3.connect(tmp_path / "account.db") as db:
        assert db.execute("SELECT count(*) FROM fills").fetchone()[0] == len(result["buys"])


def test_holding_days_use_complete_calendar_even_when_paper_skipped_a_session(tmp_path):
    from scripts.generate_ops_report import holding_days
    market = tmp_path / "market.db"
    assert holding_days(market, "20261204", "20261208") is None
    with sqlite3.connect(market) as db:
        db.execute("CREATE TABLE trade_cal(cal_date TEXT, is_open INT)")
        db.executemany("INSERT INTO trade_cal VALUES (?,?)", [
            ("20261204", 1), ("20261205", 0), ("20261206", 0), ("20261207", 1), ("20261208", 1)])
        db.commit()
        assert holding_days(market, "20261204", "20261208") == 2
        db.execute("DELETE FROM trade_cal WHERE cal_date='20261207'")
    assert holding_days(market, "20261204", "20261208") is None


def test_version_hash_includes_execution_code_and_risk_mode(tmp_path):
    from dss.performance.identity import source_id, identity
    from dss.backtest.replay import Replay

    strategy = tmp_path/"dss/strategies/rotation.py"
    strategy.parent.mkdir(parents=True)
    strategy.write_text("risk = 1")
    before = source_id(tmp_path)
    strategy.write_text("risk = 2")
    assert source_id(tmp_path) != before
    registry, manifests, _ = platform_cli.load_strategy_registry()
    def key(replay):
        return identity(manifests, registry, FeeModel(), 100000, replay)[0]
    assert key(None) == key(Replay()) == key(Replay(max_positions=5))
    assert len({key(None), key(Replay(sticky_pause=True)), key(Replay(observe_pause=True))}) == 3
    assert key(Replay(registry=registry, max_positions=1)) != key(Replay(registry=registry, max_positions=5))


def test_observation_timing_and_downgrade_paths():
    from dss.performance.observations import sample_kind
    p = dict(run_kind="intraday", blocked_by_data=False, trade_date="20261211")
    assert sample_kind(dict(p, data_as_of="2026-12-11T06:30:05+00:00")) == "paper_1430"
    for bad in ["2026-12-11T14:31:00", "2026-12-10T14:30:00", None]:
        assert sample_kind(dict(p, data_as_of=bad)) == "off_slot"
    assert sample_kind(dict(p, blocked_by_data=True)) == "blocked"
    assert sample_kind(dict(p, run_kind="replay")) == "replay"
