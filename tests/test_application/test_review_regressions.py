from types import SimpleNamespace

import pandas as pd
import pytest

from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.analysis_engine.features import compute_feature_panel, row_to_features
from dss.backtest.replay import PanelFeed
from dss.strategies.short_rotation import SizeSwitch


def test_ex_date_continuous_prices():
    days = pd.bdate_range(end="2026-06-15", periods=25).strftime("%Y%m%d")
    rows = [dict(ts_code="600496.SH", trade_date=d, close=3.84, pre_close=3.84,
                 high=3.84, low=3.84, open=3.84, vol=100, amount=20000) for d in days]
    rows[-1].update(close=3.61, open=3.62, high=3.62, low=3.61, pre_close=3.62)
    panel = compute_feature_panel(pd.DataFrame(rows))
    today = row_to_features(panel.iloc[-1])
    assert today["close"] == 3.61
    assert today["ret_20d"] == pytest.approx((3.61 / 3.62 - 1) * 100)
    assert today["ma5"] == pytest.approx((3.62 * 4 + 3.61) / 5)
    assert panel.iloc[-2].ma5 == pytest.approx(3.84)


def test_calendar_hole():
    dates = ["20261207", "20261208", "20261209"]
    panel = pd.DataFrame(dict(trade_date=dates[::2], ts_code=["600496.SH"]*2, pct_chg=[1, 2]))
    with pytest.raises(ValueError):
        PanelFeed(panel, dict.fromkeys(dates, {}))


def test_nonfinite_exit():
    p = SimpleNamespace(ts_code="600496.SH", position_id="a", entry_date="20261207",
                        entry_price=10, stop_price=9)
    s = SimpleNamespace(index_state={}, trade_date="20261208", as_of="20261208",
                        features={p.ts_code: {"close": float("inf")}})
    assert SizeSwitch().plan_exit(p, s) is None


def test_ledger_transaction_on_invalid_capital(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = SqliteLedgerAdapter(path, 100000)
    ledger.conn.execute("""INSERT INTO equity_snapshots
        (snapshot_date, equity, realized_pnl, unrealized_pnl, cash, gross_exposure, created_at)
        VALUES ('20261211', 100000, 0, 0, 100000, 0, 't')""")
    ledger.conn.commit()
    ledger.close()
    ledger = SqliteLedgerAdapter(path, 200000)
    with pytest.raises(ValueError):
        ledger.begin_cycle()
    assert not ledger.conn.in_transaction and not ledger._in_cycle
    ledger.close()
    ledger = SqliteLedgerAdapter(path)
    ledger.begin_cycle()
    assert ledger.initial_equity == 100000
    ledger.close()


def test_cooldown_requires_sessions_data_and_persists_half_risk(tmp_path):
    dates = list(pd.bdate_range("2026-12-07", periods=13).strftime("%Y%m%d"))
    path = tmp_path / "paper.db"
    for i, day in enumerate(dates):
        ledger = SqliteLedgerAdapter(path, 100000)
        reason = ledger.risk_pause(day, 89000, persist=True, automatic=True,
                                   sessions=dates[:i+1], ready=i != 5)
        assert bool(reason) == (i < 6)
        assert ledger.risk_multiplier == (.5 if 6 <= i < 11 else 1)
        ledger.close()
    ledger = SqliteLedgerAdapter(path, 100000)
    assert [r[0] for r in ledger.conn.execute("SELECT action FROM risk_events ORDER BY id")] == [
        "COOLDOWN", "RESUME_HALF"]
    ledger.close()


def test_equity_link_is_applied_once_and_settled(tmp_path):
    from dss.domain.models import Trade
    from dss.platform_cli import run_platform_daily
    from tests.test_application.test_platform_cli import _FakeMarketData, _make_snapshots
    from dataclasses import replace

    db = tmp_path / "paper.db"
    ledger = SqliteLedgerAdapter(db, 100000)
    code = "600496.SH"
    ledger.record_fill(Trade("t", "p", "size-switch-v1", "size-switch-v1", code,
                             "buy", 3.84, 1000, "20260612", fees=5), stop_price=3.69)
    ledger.close()
    sample = _make_snapshots()["20261207"]
    snaps = {}
    for day, price in [("20260615", 3.61), ("20260616", 3.9)]:
        snaps[day] = replace(sample, trade_date=day, as_of=day, features={code: {
            "close": price, "price_links": (("20260615", 3.84/3.62),), "vol": 100}})
    def run(day):
        return run_platform_daily(trade_date=day, db_path=db, market_data=_FakeMarketData(snaps),
                                  initial_equity=100000, report_dir=tmp_path, mode="paper")
    first = run("20260615")
    assert not first["sells"]
    assert first["account"]["equity"] == pytest.approx(99984.39, abs=.01)
    assert first["account"]["equity"] == run("20260615")["account"]["equity"]
    closed = run("20260616")
    assert closed["sells"][0]["reason"] == "TARGET"
    assert closed["account"]["cash"] == pytest.approx(100000+closed["sells"][0]["net_pnl"])
    assert closed["sells"][0]["exit_price"] == 3.9
    ledger = SqliteLedgerAdapter(db, 100000)
    try:
        assert ledger.conn.execute("SELECT highest_price FROM positions").fetchone()[0] == pytest.approx(3.9*3.84/3.62)
        with pytest.raises(RuntimeError, match="交易事务"):
            ledger.adjustment_ratios([], {}, "20260616", True)
    finally:
        ledger.close()


def test_repeat_preserves_first_instructions(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from datetime import datetime
    from dss import platform_cli
    from tests.test_application.test_platform_p0 import run, _make_snapshots

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 7, 14, 30)

    monkeypatch.setattr(platform_cli, "datetime", Clock)
    snaps = _make_snapshots()
    first, second = run(tmp_path, snaps), run(tmp_path, snaps)
    assert first["report_json"] != second["report_json"]
    assert first["buys"] and not second["buys"]
    assert len(second["daily_fills"]) == len(first["buys"])
    assert json.loads(Path(first["report_json"]).read_text())["buys"] == first["buys"]
    latest = json.loads((tmp_path / "platform_latest_20261207.json").read_text())
    assert latest["buys"] == [] and latest["daily_fills"] == second["daily_fills"]


@pytest.mark.parametrize("bad", [None, 0, float("inf")])
def test_invalid_reference_blocks_discontinuous_prices(bad):
    rows = [dict(ts_code="600496.SH", trade_date=day, close=3.84, pre_close=3.84,
                 high=3.84, low=3.84, open=3.84, vol=100) for day in ("20260612", "20260615")]
    rows[-1].update(close=3.61, pre_close=bad)
    panel = compute_feature_panel(pd.DataFrame(rows))
    assert not row_to_features(panel.iloc[0])["stale"]
    assert row_to_features(panel.iloc[1])["stale"]


def test_summary_keeps_retired_and_inactive_strategies(tmp_path):
    import json
    from pathlib import Path
    from scripts.summarize_replay import summarize
    from tests.test_application.test_platform_p0 import run, _make_snapshots

    snapshots = _make_snapshots()
    first = run(tmp_path, snapshots)
    last = run(tmp_path, snapshots, day="20261208")
    for result, ids in [(first, ["inactive"]), (last, ["replacement"])]:
        report = Path(result["report_json"])
        report.write_text(json.dumps({**json.loads(report.read_text()), "enabled_strategies": ids}))
    (tmp_path / "account.db").rename(tmp_path / "ledger.db")
    results = []
    summarize(Path(first["report_json"]).parent, "test", 100000, results, [], [])
    assert {"inactive", "replacement", first["buys"][0]["strategy_id"]} <= {r["strategy"] for r in results}


def test_manual_pause_never_becomes_automatic(tmp_path):
    dates = list(pd.bdate_range("2026-12-07", periods=9).strftime("%Y%m%d"))
    ledger = SqliteLedgerAdapter(tmp_path / "ledger.db", 100000)
    try:
        reason = ledger.risk_pause(dates[0], 90000, persist=True)
        assert reason
        assert ledger.risk_pause(dates[-1], 100000, persist=True, automatic=True,
                                 sessions=dates, ready=True) == reason
        assert [r[0] for r in ledger.conn.execute("SELECT action FROM risk_events")] == ["STOP_NEW"]
    finally:
        ledger.close()


def test_half_risk_can_pause_again(tmp_path):
    dates = list(pd.bdate_range("2026-12-07", periods=8).strftime("%Y%m%d"))
    ledger = SqliteLedgerAdapter(tmp_path / "ledger.db", 100000)
    try:
        options = dict(persist=True, automatic=True, sessions=dates, ready=True)
        assert ledger.risk_pause(dates[0], 90000, **options)
        assert ledger.risk_pause(dates[5], 90000, **options) == ""
        assert ledger.risk_multiplier == .5
        assert ledger.risk_pause(dates[6], 81000, **options)
        assert ledger.risk_pause(dates[7], 82000, **options)
        assert [r[0] for r in ledger.conn.execute("SELECT action FROM risk_events ORDER BY id")] == [
            "COOLDOWN", "RESUME_HALF", "COOLDOWN"]
    finally:
        ledger.close()


def test_links_are_shared_only_until_next_event_and_never_leak():
    rows = [dict(ts_code=code, trade_date=str(i), close=10, pre_close=price,
                 high=10, low=10, open=10, vol=100)
            for code in ["000001.SZ", "000002.SZ"]
            for i, price in enumerate([10, 5, 10, 2, 10])]
    panel = compute_feature_panel(pd.DataFrame(rows))
    assert panel.iloc[0].price_links is None and panel.iloc[5].price_links is None
    assert panel.iloc[1].price_links == (("1", 2),)
    assert panel.iloc[2].price_links is panel.iloc[1].price_links
    assert panel.iloc[4].price_links == (("1", 2), ("3", 5))
    assert panel.iloc[6].price_links == (("1", 2),)
