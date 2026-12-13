from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from dss import platform_cli, swing_cli
from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.application.use_cases import AllocateCapital, SignalBatch
from dss.backtest.paper import deviation_report
from dss.bootstrap import build_platform
from dss.data_layer.trading_calendar import TradeCalendar
from dss.data_layer.warehouse import Warehouse
from dss.decision_core.swing_pool import SwingPool
from dss.domain.kill_switch import KillMode, KillScope, KillSwitchRegistry
from dss.domain.models import (
    Horizon,
    MarketSnapshot,
    Position,
    Signal,
    SignalAction,
    StrategyMetadata,
    StrategyReview,
)
from dss.kernel.registry import StrategyRegistry
from dss.strategies.momentum_swing import MomentumSwingStrategy


class _FakeMarketData:
    def __init__(self, snapshots):
        self._snaps = snapshots

    def snapshot(self, trade_date, as_of=None, codes=None):
        return self._snaps[trade_date]

    def sector_map(self):
        return {"000001.SZ": "银行", "000002.SZ": "地产", "000004.SZ": "科技"}

    def name_map(self):
        return {"000001.SZ": "平安银行", "000002.SZ": "万科A", "000004.SZ": "国华网安"}


def _feature(close=10.0, **overrides):
    base = dict(
        open=close * 0.99, high=close * 1.02, low=close * 0.98, close=close,
        pct_chg=3.0, vol_ratio=1.8, close_pos=0.85, amount=50_000_000, vol=50_000,
        ma5=close * 0.99, ma10=close * 0.98, ma20=close * 0.95, ma60=close * 0.90,
        atr14=0.35, rsi6=40.0, rsi2=50.0, bias20=-1.0, boll_lower=close * 0.90,
        prev_high=close * 1.01, high_20=close * 1.05, swing_low_10=close * 0.94,
        ret_5d=1.0, ret_20d=-8.0, total_mv=1e10, listed_days=500, amount_ma20=1.5e8,
        is_st=False, suspended=False, is_limit_up=False, is_one_word=False,
        in_earnings_window=False, in_unlock_window=False, data_gap="", stale=False,
    )
    base.update(overrides)
    return base


def _make_snapshots():
    day1 = MarketSnapshot(
        as_of="2026-12-07T14:30:00",
        trade_date="20261207",
        source="warehouse",
        adjustment="none",
        is_intraday=False,
        index_state={
            "strategic_score": 75.0,
            "tactical_score": 60.0,
            "regime": "uptrend",
            "breadth_today": 0.65,
            "breadth_thrust": False,
            "data_complete": True,
            "index_ret_20d": 2.0,
        },
        features={
            "000001.SZ": _feature(close=10.0, ret_20d=-12.0, pct_chg=4.0, vol_ratio=1.2),
            "000002.SZ": _feature(close=20.0, ret_20d=8.0, rsi6=36.0, vol_ratio=1.0, open=19.8),
        },
    )
    day2 = MarketSnapshot(
        as_of="2026-12-08T14:30:00",
        trade_date="20261208",
        source="warehouse",
        adjustment="none",
        is_intraday=False,
        index_state={
            "strategic_score": 70.0,
            "tactical_score": 55.0,
            "regime": "uptrend",
            "breadth_today": 0.55,
            "breadth_thrust": False,
            "data_complete": True,
            "index_ret_20d": 2.0,
        },
        features={
            "000001.SZ": _feature(close=10.6, ret_20d=-6.0, pct_chg=6.0),
            "000002.SZ": _feature(close=20.5, ret_20d=9.0, rsi6=55.0),
        },
    )
    return {"20261207": day1, "20261208": day2}


def test_default_manifest_loads_and_validates():
    registry, manifests, digest = platform_cli.load_strategy_registry()
    enabled_ids = [s.metadata.strategy_id for s in registry.enabled()]
    assert enabled_ids == ["size-switch-v1"]
    assert registry.get("size-switch-v1").metadata.capital_weight == 1.0
    assert len(digest) == 64


def test_p0_manifest_loads_and_validates():
    registry, manifests, digest = platform_cli.load_strategy_registry(
        platform_cli.DEFAULT_MANIFEST_PATH.with_name("strategies_p0.json"))
    assert {s.metadata.strategy_id for s in registry.enabled()} == {
        "reversal-lowliq-v1",
        "trend-pullback-v2",
        "momentum-daily-v2",
        "oversold-reversal-v2",
    }
    assert any(m.strategy_id == "momentum-daily-v1" and not m.enabled for m in manifests)
    assert len(digest) == 64


def test_off_mode_reports_without_writing_ledger(tmp_path):
    db = tmp_path / "decisions.db"
    res = platform_cli.run_platform_daily(
        trade_date="20261207",
        mode="off",
        db_path=db,
        report_dir=tmp_path / "reports",
        market_data=_FakeMarketData(_make_snapshots()),
        initial_equity=1_000_000.0,
    )
    assert res["persisted"] is False
    assert res["mode"] == "off"
    assert (tmp_path / "reports" / "platform_daily_20261207.md").exists()
    assert (tmp_path / "reports" / "platform_daily_20261207.json").exists()

    ledger = SqliteLedgerAdapter(db_path=str(db), initial_equity=1_000_000.0)
    try:
        assert ledger.positions() == []
        assert ledger.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        assert ledger.conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 0
    finally:
        ledger.close()


def test_paper_mode_persists_multi_day_t_plus_one_and_is_idempotent(tmp_path):
    db = tmp_path / "decisions.db"
    snaps = _make_snapshots()
    md = _FakeMarketData(snaps)

    day1 = platform_cli.run_platform_daily(
        trade_date="20261207",
        mode="paper",
        db_path=db,
        report_dir=tmp_path / "reports",
        market_data=md,
        initial_equity=1_000_000.0,
    )
    assert day1["persisted"] is True
    assert len(day1["buys"]) >= 1
    assert len(day1["open_positions"]) == len(day1["buys"])
    assert day1["account"]["cash"] < 1_000_000.0

    # 同一天重复运行幂等：不新增重复持仓或成交
    day1_again = platform_cli.run_platform_daily(
        trade_date="20261207",
        mode="paper",
        db_path=db,
        report_dir=tmp_path / "reports",
        market_data=md,
        initial_equity=1_000_000.0,
    )
    assert len(day1_again["open_positions"]) == len(day1["open_positions"])

    # 次日运行：T+1 已满足，符合退出条件的策略应卖出并记录平仓绩效
    day2 = platform_cli.run_platform_daily(
        trade_date="20261208",
        mode="paper",
        db_path=db,
        report_dir=tmp_path / "reports",
        market_data=md,
        initial_equity=1_000_000.0,
    )
    assert day2["persisted"] is True
    assert len(day2["sells"]) >= 1

    ledger = SqliteLedgerAdapter(db_path=str(db), initial_equity=1_000_000.0)
    try:
        closed = ledger.closed_positions(include_legacy=False)
        assert len(closed) >= 1
        snap_count = ledger.conn.execute("SELECT COUNT(*) FROM equity_snapshots").fetchone()[0]
        assert snap_count == 2
        dev = deviation_report(
            {"avg_pnl_pct": 0.5, "win_rate": 55.0, "max_drawdown_pct": -10.0, "count": 100},
            {"avg_pnl_pct": closed[0]["pnl_pct"], "win_rate": 100.0, "max_drawdown_pct": 0.0, "count": len(closed)},
            tolerance_pct=50.0,
        )
        assert "deltas" in dev
    finally:
        ledger.close()


def test_portfolio_stress_same_stock_correlation_and_kill_switch():
    class _DummyStrat:
        def __init__(self, sid):
            self.metadata = StrategyMetadata(
                strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_5D,
                capital_weight=0.2, max_hold_days=5,
                risk_profile={"risk_per_trade_pct": 0.005, "max_position_pct": 0.2},
            )

        def build_universe(self, snapshot, portfolio):
            return []

        def generate_signals(self, snapshot, portfolio):
            return []

        def review_position(self, position, snapshot):
            return StrategyReview(self.metadata.strategy_id, position.ts_code, snapshot.as_of)

        def plan_exit(self, position, snapshot):
            return None

    reg = StrategyRegistry()
    reg.register(_DummyStrat("strat-a"))
    reg.register(_DummyStrat("strat-b"))
    alloc = AllocateCapital(reg, max_correlated_positions=1, correlation_threshold=0.7)

    snap = MarketSnapshot(as_of="2026-12-07T14:30:00", trade_date="20261207", source="fake", adjustment="none", is_intraday=False)
    existing = Position("p0", "strat-a", "sleeve-a", "000001.SZ", 1000, 10.0, "20261204", stop_price=9.5)
    signals = [
        Signal("strat-b", "000001.SZ", SignalAction.BUY, snap.as_of, 0.9, 10.0, 9.5, sleeve_id="sleeve-b"),
        Signal("strat-b", "000002.SZ", SignalAction.BUY, snap.as_of, 0.8, 10.0, 9.5, sleeve_id="sleeve-b"),
    ]
    res = alloc.run(
        SignalBatch("20261207", snap, signals),
        {
            "equity": 1_000_000.0,
            "cash": 990_000.0,
            "positions": [existing],
            "correlations": {"000001.SZ|000002.SZ": 0.85},
            "sectors": {"000001.SZ": "银行", "000002.SZ": "金融"},
        },
    )
    reasons = {r.signal.ts_code: r.reason for r in res.rejections}
    assert reasons["000001.SZ"] == "already_held"
    assert reasons["000002.SZ"] == "max_correlated_positions"

    ks = KillSwitchRegistry()
    ks.trigger(KillScope.SLEEVE, "sleeve-b", KillMode.REDUCE_ONLY, "单 sleeve 压力熔断")
    ks.trigger(KillScope.INSTRUMENT, "000004.SZ", KillMode.HALT, "标的熔断")
    ks.trigger(KillScope.ACCOUNT, "account", KillMode.HALT, "账户熔断")
    from dss.domain.models import OrderIntent

    allowed_acct, why_acct = ks.allows(OrderIntent("i1", "strat-a", "sleeve-a", "000003.SZ", "buy", 100, 10.0, snap.as_of))
    assert allowed_acct is False and why_acct == "ACCOUNT_HALT"


def test_bridge_shadow_parity_in_trading_kernel(tmp_path):
    legacy_payload = {
        "date": "20261207",
        "new_picks": [{
            "ts_code": "000001.SZ", "name": "平安银行",
            "entry_price": 10.0, "stop_loss": 9.5, "take_profit": 10.8,
            "buy_composite_score": 82.0,
        }],
        "pool_review": {
            "sell_decisions": [{
                "ts_code": "000002.SZ", "exit_price": 9.6,
                "reason": "RULE_STOP_LOSS", "confidence": 95,
            }],
        },
    }
    strat = MomentumSwingStrategy(legacy_payload)
    reg = StrategyRegistry()
    reg.register(strat)
    snap = MarketSnapshot(as_of="2026-12-07T14:30:00", trade_date="20261207", source="shadow", adjustment="none", is_intraday=False)
    platform = build_platform(
        "shadow",
        reg,
        TradeCalendar({"20261207": True}),
        market_data=platform_cli._StaticSnapshotAdapter(snap),
        db_path=tmp_path / "shadow.db",
        initial_equity=1_000_000.0,
    )
    out = platform.kernel.run_once("20261207")
    assert [s.ts_code for s in out["signals"]] == ["000001.SZ"]
    assert out["executions"] == []
    rev = strat.review_position(
        Position("p2", strat.metadata.strategy_id, "swing-legacy", "000002.SZ", 100, 10.0, "20261204"),
        snap,
    )
    assert rev.action is SignalAction.SELL


def test_swing_cli_default_routes_to_platform_and_legacy_rollback(monkeypatch):
    called = []
    monkeypatch.delenv("DSS_LEGACY_SWING", raising=False)
    monkeypatch.setattr(platform_cli, "cmd_status", lambda args: called.append("platform_status") or 0)
    rc = swing_cli.main(["status"])
    assert rc == 0 and called == ["platform_status"]

    # 回滚开关校验
    assert swing_cli.use_legacy_swing(SimpleNamespace(legacy=False)) is False
    assert swing_cli.use_legacy_swing(SimpleNamespace(legacy=True)) is True
    monkeypatch.setenv("DSS_LEGACY_SWING", "1")
    assert swing_cli.use_legacy_swing(SimpleNamespace(legacy=False)) is True


def test_swing_pool_readonly_retirement_and_export(tmp_path):
    pool_file = tmp_path / "swing_pool.json"
    pool_file.write_text(json.dumps({
        "version": "1.0",
        "pool": [],
        "trade_history": [{
            "ts_code": "000001.SZ", "buy_date": "20261101", "sell_date": "20261103",
            "buy_price": 10.0, "sell_price": 10.5, "pnl_pct": 5.0,
        }],
    }), encoding="utf-8")

    ro_pool = SwingPool(SimpleNamespace(SWING_POOL_FILE=pool_file), read_only=True)
    exported = ro_pool.export_readonly()
    assert exported["readonly"] is True
    assert len(exported["trade_history"]) == 1
    assert exported["summary"]["total_trades"] == 1

    with pytest.raises(PermissionError):
        ro_pool.add_to_pool("000002.SZ", "万科A", "20261207", 20.0)


def test_platform_market_data_adapter_reads_warehouse(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    try:
        daily_rows = []
        idx_rows = []
        br_rows = []
        dates = [d.strftime("%Y%m%d") for d in pd.bdate_range("2025-10-01", periods=70)]
        for i, d in enumerate(dates):
            daily_rows.append({
                "trade_date": d, "ts_code": "000001.SZ",
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.0 + i * 0.05,
                "vol": 100000, "amount": 2e8, "pct_chg": 0.5,
            })
            idx_rows.append({
                "trade_date": d, "ts_code": "000001.SH",
                "open": 3000.0, "high": 3020.0, "low": 2990.0, "close": 3000.0 + i * 5.0,
                "pct_chg": 0.2,
            })
            br_rows.append({"trade_date": d, "up_ratio": 0.6, "coverage": 1, "source": "daily", "as_of": d})
        wh.upsert_df("daily", pd.DataFrame(daily_rows), ("trade_date", "ts_code"))
        wh.upsert_df("index_daily", pd.DataFrame(idx_rows), ("trade_date", "ts_code"))
        wh.upsert_df("breadth", pd.DataFrame(br_rows), ("trade_date",))
        wh.upsert_df("stock_basic", pd.DataFrame([{"ts_code": "000001.SZ", "name": "平安银行", "industry": "银行", "list_date": "19910403"}]), ("ts_code",))

        target = dates[-1]
        iso_target = f"{target[:4]}-{target[4:6]}-{target[6:8]}T15:00:00"
        adapter = PlatformMarketDataAdapter(wh, batch_client=None, sync_missing=False, lookback_days=140)
        snap = adapter.snapshot(target, iso_target)
        assert snap.source == "warehouse"
        assert "000001.SZ" in snap.features
        assert snap.index_state["data_complete"] is True
        assert adapter.sector_map()["000001.SZ"] == "银行"
    finally:
        wh.close()


def test_platform_market_data_intraday_uses_sh000001_and_carries_st_mcap(tmp_path):
    from dss.data_layer.data_status import DataUnavailable

    wh = Warehouse(tmp_path / "market.db")
    try:
        dates = [d.strftime("%Y%m%d") for d in pd.bdate_range("2025-10-01", periods=65)]
        hist_dates, today = dates[:-1], dates[-1]
        daily_rows, basic_rows, idx_rows, br_rows = [], [], [], []
        for i, d in enumerate(hist_dates):
            for code in ("000001.SZ", "000002.SZ"):
                daily_rows.append({
                    "trade_date": d, "ts_code": code,
                    "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.0 + i * 0.02,
                    "vol": 100000, "amount": 2e8, "pct_chg": 0.2,
                })
                basic_rows.append({"trade_date": d, "ts_code": code, "total_mv": 1e10, "circ_mv": 1e10})
            idx_rows.append({
                "trade_date": d, "ts_code": "000001.SH",
                "open": 3200.0, "high": 3220.0, "low": 3190.0, "close": 3200.0 + i * 2.0,
                "pct_chg": 0.1,
            })
            br_rows.append({"trade_date": d, "up_ratio": 0.55, "coverage": 2, "source": "daily", "as_of": d})
        wh.upsert_df("daily", pd.DataFrame(daily_rows), ("trade_date", "ts_code"))
        wh.upsert_df("daily_basic", pd.DataFrame(basic_rows), ("trade_date", "ts_code"))
        wh.upsert_df("stock_st", pd.DataFrame([{"trade_date": hist_dates[-1], "ts_code": "000002.SZ"}]), ("trade_date", "ts_code"))
        wh.upsert_df("index_daily", pd.DataFrame(idx_rows), ("trade_date", "ts_code"))
        wh.upsert_df("breadth", pd.DataFrame(br_rows), ("trade_date",))
        wh.upsert_df("stock_basic", pd.DataFrame([
            {"ts_code": "000001.SZ", "name": "平安银行", "industry": "银行", "list_date": "19910403"},
            {"ts_code": "000002.SZ", "name": "ST测试", "industry": "地产", "list_date": "19910403"},
        ]), ("ts_code",))

        seen_calls = []

        class _FakeBatch:
            def __init__(self, quote_date):
                self.quote_time = "14:30:05"
                self.quote_date = quote_date
                self.index_pre_close = 3330.0

            def realtime_quotes(self, codes):
                seen_calls.append(list(codes))
                if codes == ["sh000300"]:
                    return {"000300": {"date": self.quote_date, "time": "14:30:08", "price": 4200.0}}
                if codes == ["sh000001"]:
                    return {"sh000001": {"date": self.quote_date, "time": "14:30:05", "price": 3350.0, "pre_close": self.index_pre_close, "open": 3335.0, "high": 3360.0, "low": 3325.0}}
                return {
                    "000001.SZ": {"date": self.quote_date, "time": self.quote_time, "name": "平安银行", "price": 12.0, "pre_close": 11.5, "open": 11.6, "high": 12.1, "low": 11.5, "volume": 20000000, "amount": 2.4e8},
                    "000002.SZ": {"date": self.quote_date, "time": self.quote_time, "name": "ST测试", "price": 11.0, "pre_close": 11.1, "open": 11.1, "high": 11.2, "low": 10.9, "volume": 10000000, "amount": 1.1e8},
                }

        # 1. 盘中日期匹配（显式使用带连字符的 ISO 时间戳，回归验证 YYYYMMDD vs ISO-8601 比较）：
        #    指数必须查 sh000001，ST 与市值正确延续
        iso_as_of = f"{today[:4]}-{today[4:6]}-{today[6:8]}T14:30:07"
        adapter = PlatformMarketDataAdapter(wh, batch_client=_FakeBatch(today), sync_missing=False, lookback_days=140)
        snap = adapter.snapshot(today, iso_as_of)
        assert snap.source == "realtime" and snap.is_intraday is True
        assert snap.index_state["data_complete"] is True
        assert ["sh000001"] in seen_calls
        assert snap.features["000001.SZ"]["quote_time"] == "14:30:05"
        assert snap.features["000001.SZ"]["total_mv"] == 1e10
        assert snap.features["000001.SZ"]["is_st"] is False
        assert snap.features["000002.SZ"]["is_st"] is True
        assert not snap.index_state.get("benchmark_close")
        # 显式时点不向前移动。实时采集使用所有请求完成后的时间。
        from datetime import datetime, timedelta
        start = datetime.fromisoformat(iso_as_of)
        steps = iter([start, start, start + timedelta(seconds=1)])
        live = PlatformMarketDataAdapter(wh, batch_client=_FakeBatch(today),
                                         sync_missing=False, lookback_days=140, clock=lambda: next(steps))
        assert live.snapshot(today).index_state["benchmark_close"] == 4200.0

        for invalid in ("09:31:00", "14:30:08", None):
            adapter.batch_client.quote_time = invalid
            with pytest.raises(DataUnavailable, match="覆盖不足"):
                adapter.snapshot(today, iso_as_of)
        adapter.batch_client.quote_time = "14:30:05"
        for invalid in (float("nan"), float("inf"), 0, None):
            adapter.batch_client.index_pre_close = invalid
            with pytest.raises(DataUnavailable, match="sh000001"):
                adapter.snapshot(today, iso_as_of)

        # 2. 非交易日/开盘前旧日期实时快照：必须 fail-closed 抛 DataUnavailable
        stale_adapter = PlatformMarketDataAdapter(wh, batch_client=_FakeBatch(hist_dates[-1]), sync_missing=False, lookback_days=140)
        stale_iso = f"{today[:4]}-{today[4:6]}-{today[6:8]}T09:00:00"
        with pytest.raises(DataUnavailable):
            stale_adapter.snapshot(today, stale_iso)
    finally:
        wh.close()


def test_run_platform_daily_intraday_end_to_end_with_real_adapter(tmp_path):
    """端到端测试：run_platform_daily 直连真实 PlatformMarketDataAdapter 走盘中实时路径，
    使用系统真实 datetime.now().isoformat(timespec="seconds")，不得误触发 DATA_UNAVAILABLE。"""
    from datetime import datetime

    today = datetime.now().strftime("%Y%m%d")
    hist_dates = [
        d.strftime("%Y%m%d")
        for d in pd.bdate_range(end=pd.Timestamp(today) - pd.Timedelta(days=1), periods=64)
    ]

    wh = Warehouse(tmp_path / "e2e_market.db")
    try:
        daily_rows, basic_rows, idx_rows, br_rows = [], [], [], []
        for i, d in enumerate(hist_dates):
            daily_rows.append({
                "trade_date": d, "ts_code": "000001.SZ",
                "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.0 + i * 0.02,
                "vol": 100000, "amount": 2e8, "pct_chg": 0.2,
            })
            basic_rows.append({"trade_date": d, "ts_code": "000001.SZ", "total_mv": 1e10, "circ_mv": 1e10})
            idx_rows.append({
                "trade_date": d, "ts_code": "000001.SH",
                "open": 3200.0, "high": 3220.0, "low": 3190.0, "close": 3200.0 + i * 2.0,
                "pct_chg": 0.1,
            })
            br_rows.append({"trade_date": d, "up_ratio": 0.55, "coverage": 1, "source": "daily", "as_of": d})
        wh.upsert_df("daily", pd.DataFrame(daily_rows), ("trade_date", "ts_code"))
        wh.upsert_df("daily_basic", pd.DataFrame(basic_rows), ("trade_date", "ts_code"))
        wh.upsert_df("index_daily", pd.DataFrame(idx_rows), ("trade_date", "ts_code"))
        wh.upsert_df("breadth", pd.DataFrame(br_rows), ("trade_date",))
        wh.upsert_df(
            "stock_basic",
            pd.DataFrame([{"ts_code": "000001.SZ", "name": "平安银行", "industry": "银行", "list_date": "19910403"}]),
            ("ts_code",),
        )

        class _RealtimeBatch:
            def realtime_quotes(self, codes):
                if codes == ["sh000001"]:
                    return {"sh000001": {"date": today, "time": datetime.now().strftime("%H:%M:%S"), "price": 3350.0, "pre_close": 3330.0, "open": 3335.0, "high": 3360.0, "low": 3325.0}}
                return {
                    "000001.SZ": {
                        "date": today, "time": datetime.now().strftime("%H:%M:%S"), "name": "平安银行", "price": 11.8, "pre_close": 11.5,
                        "open": 11.6, "high": 11.9, "low": 11.5, "volume": 20000000, "amount": 2.4e8,
                    }
                }

        real_adapter = PlatformMarketDataAdapter(wh, batch_client=_RealtimeBatch(), sync_missing=False, lookback_days=140)
        res = platform_cli.run_platform_daily(
            trade_date=today,
            mode="paper",
            db_path=tmp_path / "e2e_decisions.db",
            report_dir=tmp_path / "e2e_reports",
            market_data=real_adapter,
            initial_equity=1_000_000.0,
        )
        assert res["blocked_by_data"] is False, f"unexpected data block: {res.get('data_error')}"
        assert res["data_source"] == "realtime"
        assert res["regime"]["data_complete"] is True
        assert res["regime"]["regime"] != "crisis"
        assert (tmp_path / "e2e_reports" / f"platform_daily_{today}.md").exists()
    finally:
        wh.close()


def test_manual_buy_and_sell_route_to_platform_ledger(tmp_path, monkeypatch):
    from dss.config import Config

    db = tmp_path / "manual.db"
    monkeypatch.delenv("DSS_LEGACY_SWING", raising=False)
    monkeypatch.setattr(Config, "TRADING_MODE", "paper")
    monkeypatch.setattr(Config, "KILL_SWITCH_FILE", tmp_path / "ks.json")

    rc_buy = swing_cli.main([
        "buy", "000002.SZ", "--price", "18.50", "--qty", "200",
        "--date", "20261207", "--db", str(db),
    ])
    assert rc_buy == 0

    ledger = SqliteLedgerAdapter(db_path=str(db), initial_equity=1_000_000.0)
    try:
        positions = ledger.positions()
        assert len(positions) == 1
        assert positions[0].ts_code == "000002.SZ"
        assert positions[0].qty == 200
        assert positions[0].strategy_id == "manual"
    finally:
        ledger.close()

    rc_sell = swing_cli.main([
        "sell", "000002.SZ", "--price", "19.20", "--reason", "TAKE_PROFIT",
        "--date", "20261208", "--db", str(db),
    ])
    assert rc_sell == 0

    ledger = SqliteLedgerAdapter(db_path=str(db), initial_equity=1_000_000.0)
    try:
        assert ledger.positions() == []
        closed = ledger.closed_positions(include_legacy=False)
        assert len(closed) == 1
        assert closed[0]["exit_price"] == 19.20
    finally:
        ledger.close()
