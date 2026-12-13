"""跨日回归：使用和 14:30 调度相同的入口及独立 SQLite 账本。"""
from dataclasses import replace

import pandas as pd
import pytest

from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.adapters.sim_broker import SimBroker
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.application.use_cases import AllocateCapital, SignalBatch
from dss.config import Config
from dss.data_layer.data_status import DataUnavailable
from dss.domain.models import Signal, SignalAction, Trade
from dss.performance.metrics import PerformanceEngine
from dss.platform_cli import DEFAULT_MANIFEST_PATH, run_platform_daily
from tests.test_application.test_platform_cli import _FakeMarketData, _make_snapshots
from tests.test_application.test_use_cases import GoodStrategy, registry_with, snapshot
from tests.test_data.test_batch_client import make_client


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "KILL_SWITCH_FILE", tmp_path / "kill.json")
    monkeypatch.setattr(Config, "AUDIT_DIR", tmp_path)


def run(tmp_path, snaps, day="20261207", **kwargs):
    feed = _FakeMarketData(snaps)
    feed.sessions = lambda date: sorted(d for d in snaps if d <= date)
    return run_platform_daily(trade_date=day, db_path=tmp_path / "account.db",
                              market_data=feed, initial_equity=100_000, report_dir=tmp_path,
                              manifest_path=DEFAULT_MANIFEST_PATH.with_name("strategies_p0.json"),
                              mode="paper", **kwargs)


def test_downtrend_blocks_trend_signals_and_rejected_signal_cools_down(tmp_path):
    snaps = _make_snapshots()
    s = snaps["20261207"]
    snaps["20261207"] = replace(s, index_state={**s.index_state, "regime": "downtrend",
                                                "strategic_score": 15, "breadth_today": .279})
    r = run(tmp_path, snaps)
    assert not r["buys"]
    assert any(f["error"] == "blocked_by_regime:downtrend" for f in r["failures"])
    next_day = replace(s, trade_date="20261208")
    snaps["20261208"] = next_day
    res = run(tmp_path, snaps, "20261208")
    assert all(t["strategy_id"] != "trend-pullback-v2" for t in res["signals"])


def test_calendar_counts_skipped_sessions_and_exits_at_five(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    ledger.record_fill(Trade("t", "p", "reversal-lowliq-v1", "reversal-lowliq", "000001.SZ",
                             "buy", 10, 100, "20261207", fees=5), stop_price=9.5)
    ledger.close()
    dates = ["20261207", "20261208", "20261209", "20261210", "20261211", "20261214"]
    snaps = {d: replace(_make_snapshots()["20261207"], trade_date=d) for d in dates}
    r = run(tmp_path, snaps, dates[-1])
    assert r["sells"][0]["reason"] == "TIME_STOP"
    assert r["sells"][0]["net_pnl"] < 0
    assert r["performance"]["win_rate"] == 0
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    assert ledger.closed_positions()[0]["hold_days_trading"] == 5
    ledger.close()


def test_cash_costs_and_snapshot_drawdown_are_reconciled(tmp_path):
    snaps = _make_snapshots()
    r = run(tmp_path, snaps)
    assert r["account"]["realized_pnl"] == 0
    assert r["account"]["unrealized_pnl"] < 0
    assert r["sleeve_budgets"]["reversal-lowliq"] == 18_000
    assert r["performance"]["max_drawdown_pct"] < 0
    assert all(p["qty"] % 100 == 0 for p in r["open_positions"])
    r = run(tmp_path, snaps, "20261208")
    assert r["account"]["realized_pnl"] == pytest.approx(sum(t["net_pnl"] for t in r["sells"]))
    assert sum(v["net_pnl"] for v in r["by_strategy_metrics"].values()) == pytest.approx(
        r["account"]["equity"] - 100_000)
    assert not any(s["strategy_id"] == "swing-legacy" for s in r["signals"])


def test_missing_mark_is_stale_and_preserves_last_valuation(tmp_path):
    snaps = _make_snapshots()
    run(tmp_path, snaps)
    s = snaps["20261208"]
    snaps["20261208"] = replace(s, features={})
    result = run(tmp_path, snaps, "20261208")
    assert result["blocked_by_data"] and not result["buys"]
    assert all(p["stale"] for p in result["open_positions"])


def test_rejected_orders_never_fill(tmp_path, monkeypatch):
    def reject(self, intent):
        raise RuntimeError("rejected")
    monkeypatch.setattr(SimBroker, "submit", reject)
    r = run(tmp_path, _make_snapshots())
    assert not r["buys"] and not r["open_positions"]
    assert any(f.get("stage") == "execution" for f in r["failures"])


def test_cycle_is_atomic(tmp_path, monkeypatch):
    def fail(*args):
        raise ValueError("audit unavailable")
    monkeypatch.setattr(SqliteLedgerAdapter, "save_snapshot", fail)
    with pytest.raises(ValueError, match="audit unavailable"):
        run(tmp_path, _make_snapshots())
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    for table in ("fills", "orders", "positions", "session_signals", "equity_snapshots", "daily_marks"):
        assert ledger.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    ledger.close()


def test_sticky_pause_reset_and_sell_only(tmp_path):
    snaps = _make_snapshots()
    run(tmp_path, snaps)
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    assert ledger.risk_pause("20261207", 89000, persist=True)
    ledger.close()
    r = run(tmp_path, snaps, "20261208")
    assert r["risk_pause"] and r["sells"] and not r["buys"]
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    with pytest.raises(ValueError):
        ledger.risk_event("RESET", "", "20261208", ledger.equity())
    ledger.risk_event("RESET", "复核完成", "20261208", ledger.equity())
    assert not ledger.risk_pause("20261209", ledger.equity())
    ledger.close()


def test_fee_only_losses_count_and_legacy_isolated(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100000)
    for i in range(6):
        sid = "swing-legacy" if i == 0 else "trend-pullback-v2"
        for side in ("buy", "sell"):
            ledger.record_fill(Trade(f"{i}-{side}", str(i), sid, sid, "000001.SZ", side, 10, 100,
                                     "20261207" if side == "buy" else "20261208", fees=5))
    metrics = PerformanceEngine().from_ledger_by_strategy(ledger.conn).combined.metrics
    assert metrics["count"] == 5 and metrics["avg_pnl_pct"] < 0
    assert ledger.realized_pnl() == -50
    assert "连续亏损" in ledger.risk_pause("20261208", 99950, True)
    ledger.close()


def test_new_order_reserves_position_and_correlation_in_same_batch():
    registry = registry_with(GoodStrategy())
    alloc = AllocateCapital(registry, max_correlated_positions=1)
    alloc.max_positions = 2
    batch = SignalBatch("20260105", snapshot(), [
        Signal("good", code, SignalAction.BUY, "20260105", .9, 10, 9.5, sleeve_id="momentum")
        for code in ("A", "B", "C", "D")
    ])
    result = alloc.run(batch, dict(equity=100000, cash=100000, correlations={"A|B": .95}))
    assert [t.ts_code for t in result.intents] == ["A", "C"]
    assert [t.reason for t in result.rejections] == ["max_correlated_positions", "max_positions"]


def test_empty_daily_cache_retries_and_calendar_detects_middle_gap(tmp_path):
    client, fake, wh = make_client(tmp_path)
    key = client._cache_path("daily", {"trade_date": "20260105"})
    pd.DataFrame().to_pickle(key)
    assert len(client.daily_by_date("20260105")) == 1200
    assert fake.calls["daily"] == 1
    dates = [d.strftime("%Y%m%d") for d in pd.bdate_range("20260105", periods=61)]
    wh.upsert_df("trade_cal", pd.DataFrame(dict(cal_date=dates, is_open=1)), ("cal_date",))
    wh.upsert_df("daily", pd.DataFrame({"trade_date": dates[:10]+dates[11:]}), ("trade_date",))
    with pytest.raises(DataUnavailable, match=dates[10]):
        PlatformMarketDataAdapter(wh, sync_missing=False).check_history(dates[-1])
    wh.close()


def test_historical_daily_run_isolated_from_default_ledger_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DB_PATH", tmp_path / "paper.db")
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "REPORT_DIR", tmp_path / "reports")
    snaps = _make_snapshots()
    snaps["20241209"] = replace(snaps["20261207"], trade_date="20241209")
    res = run_platform_daily(trade_date="20241209", market_data=_FakeMarketData(snaps), mode="paper")
    assert res["persisted"] and res["run_kind"] == "backfill"
    isolated = tmp_path / "replays" / "20241209"
    assert (isolated / "ledger.db").exists()
    assert (isolated / "platform_daily_20241209.json").exists()
    assert not Config.DB_PATH.exists() and not Config.REPORT_DIR.exists()


def test_intraday_coverage_uses_requested_active_stocks(tmp_path):
    client, _, wh = make_client(tmp_path)
    wh.upsert_df("stock_basic", pd.DataFrame([
        {"ts_code": "000001.SZ"}, {"ts_code": "000002.SZ"},
        {"ts_code": "000003.SZ", "delist_date": "20251230"},
    ]), ("ts_code",))

    def missing_batch(codes):
        assert set(codes) == {"000001.SZ", "000002.SZ"}
        return {"000001.SZ": {"price": 10, "pre_close": 10, "date": "20261207", "time": "14:30:00"}}

    client.realtime_quotes = missing_batch
    adapter = PlatformMarketDataAdapter(wh, client, sync_missing=False)
    with pytest.raises(DataUnavailable, match="1/2"):
        adapter._snapshot_intraday("20261207", "2026-12-07T14:30:00")
    wh.close()


def test_archived_history_does_not_change_current_account(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "account.db", 100_000)
    try:
        ledger.conn.executescript("""
            CREATE TABLE archive_positions AS SELECT * FROM positions;
            CREATE TABLE archive_fills AS SELECT * FROM fills;
            INSERT INTO archive_positions(position_id, strategy_id, status, quantity,
                                          entry_date, exit_date, entry_price, exit_price)
            VALUES ('old','old-strategy','closed',100,'20261207','20261208',10,11);
            INSERT INTO archive_fills(position_id,side,fees,slippage)
            VALUES ('old','buy',5,1),('old','sell',6,1);
        """)
        ledger.begin_cycle()
        assert ledger.cash() == ledger.equity() == 100_000
        assert not ledger.positions() and not ledger.closed_positions()
        archived, = ledger.closed_positions(include_legacy=True)
        assert archived['archived'] and archived['net_pnl'] == 87
        assert ledger.realized_pnl() == 0
        ledger.finish_cycle()
    finally:
        ledger.close()


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1.0])
def test_invalid_position_mark_blocks_entry(tmp_path, invalid):
    snaps = _make_snapshots()
    first = run(tmp_path, snaps)
    symbol = first["open_positions"][0]["ts_code"]
    snaps["20261208"].features[symbol]["close"] = invalid
    result = run(tmp_path, snaps, "20261208")
    assert result["blocked_by_data"] and not result["buys"]
    assert any(p["ts_code"] == symbol and p["stale"] for p in result["open_positions"])
    assert not any(p["ts_code"] == symbol for p in result["sells"])


def test_per_strategy_limits_and_adjusted_exposure_without_sleeves():
    from types import SimpleNamespace
    from dss.domain.models import Position

    strategy = GoodStrategy()
    strategy.metadata = replace(strategy.metadata, risk_profile={"max_positions": 1})
    alloc = AllocateCapital(registry_with(strategy))
    alloc.max_positions_per_strategy = 3
    batch = SignalBatch("20260105", snapshot(), [
        Signal("good", code, SignalAction.BUY, "20260105", .9, 10, 9.5, sleeve_id="momentum")
        for code in ("A", "B")
    ])
    portfolio = dict(equity=100000, cash=100000)
    result = alloc.run(batch, portfolio)
    assert len(result.intents) == 1 and result.rejections[0].reason == "strategy_position_limit"
    policy = SimpleNamespace(allow_new=True, exposure_cap=.05, size_multiplier=1.)
    portfolio.update(strategy_decisions={"good": policy})
    assert alloc.run(batch, portfolio).intents[0].qty == 500
    portfolio.update(positions=[Position("p", "other", "other", "X", 400, 10, "20260101")],
                     prices={"X": 10}, position_adjustments={"p": 1000})
    assert not alloc.run(batch, portfolio).intents
