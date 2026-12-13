import json
from pathlib import Path

import pandas as pd
import pytest

from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.adapters.sim_broker import SimBroker
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.adapters.system import SystemClock
from dss.adapters.tushare_market_data import TushareMarketDataAdapter
from dss.adapters.warehouse_market_data import WarehouseMarketDataAdapter
from dss.analysis_engine.features import compute_features
from dss.application.regime_service import build_regime_snapshot, load_breadth_series
from dss.data_layer.breadth import ema
from dss.data_layer.data_status import DataUnavailable
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import OrderIntent, Trade
from dss.ledger.uow import UnitOfWork
from dss.strategies.common import common_eligible

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "recorded_daily_20260105.json"


class RecordedClient:
    def daily_by_date(self, trade_date):
        rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
        return pd.DataFrame([r for r in rows if r["trade_date"] == trade_date])


def trade(tid="t1", side="buy", price=10.0, qty=100):
    return Trade(
        trade_id=tid, position_id="p1", strategy_id="momentum-daily-v1",
        sleeve_id="momentum", ts_code="000001.SZ", side=side, price=price,
        qty=qty, trade_date="20260105", fees=5.0,
    )


def test_market_data_adapters_produce_same_bars(tmp_path):
    tushare = TushareMarketDataAdapter(RecordedClient())
    wh = Warehouse(tmp_path / "market.db")
    wh.upsert_df(
        "daily",
        pd.DataFrame(json.loads(FIXTURE.read_text(encoding="utf-8"))),
        ("trade_date", "ts_code"),
    )
    warehouse = WarehouseMarketDataAdapter(wh)
    a = tushare.snapshot("20260105", "2026-01-05T14:30:00")
    b = warehouse.snapshot("20260105", "2026-01-05T14:30:00")
    assert [(x.ts_code, x.close, x.pct_chg) for x in a.bars] == [
        (x.ts_code, x.close, x.pct_chg) for x in b.bars
    ]


def test_ledger_adapters_agree_on_positions(tmp_path):
    sqlite_ledger = SqliteLedgerAdapter(tmp_path / "ledger.db", initial_equity=100000)
    sqlite_ledger.record_fill(trade())
    uow = UnitOfWork(tmp_path / "uow.db", initial_cash=100000)
    with uow:
        uow.append_fill(trade())
    a = sqlite_ledger.positions()[0]
    b = uow.positions()[0]
    assert (a.qty, a.entry_price, a.strategy_id, a.sleeve_id) == (
        b.qty, b.entry_price, b.strategy_id, b.sleeve_id
    )
    assert sqlite_ledger.equity() == 100000
    assert uow.nav({"000001.SZ": 10.0}) == 99995.0


def test_order_and_clock_ports_are_stable():
    broker = SimBroker()
    intent = OrderIntent(
        intent_id="i1", strategy_id="momentum-daily-v1", sleeve_id="momentum",
        ts_code="000001.SZ", side="buy", qty=100, price=10.0, as_of="20260105",
    )
    order_id = broker.submit(intent)
    assert order_id.startswith("sim-")
    assert broker.positions() == []
    now = SystemClock().now_iso()
    assert "T" in now and len(now) >= 19


@pytest.mark.parametrize(
    "as_of",
    [
        "20261208",
        "2026-12-08",
        "2026-12-08T14:30:07",
        "2026-12-08T14:30:07+08:00",
    ],
)
def test_as_of_format_contract_across_regime_features_and_eligibility(tmp_path, as_of):
    """契约：SystemClock.now_iso() 产出的带连字符 ISO 时间戳在所有时间边界校验中必须与 YYYYMMDD 等价，
    既不误杀当日行，也不放过未来行。"""
    dates = [d.strftime("%Y%m%d") for d in pd.bdate_range(end="2026-12-08", periods=65)]
    idx_df = pd.DataFrame([
        {"trade_date": d, "close": 3300.0 + i * 2.0}
        for i, d in enumerate(dates)
    ])
    snap = build_regime_snapshot(idx_df, [0.55] * 40, 0.60, as_of=as_of)
    assert snap.data_complete is True
    assert snap.base_regime != "crisis"

    # 未来行仍必须被拦截（不能为了兼容 ISO 而放松 anti-lookahead）
    future_df = pd.concat(
        [idx_df, pd.DataFrame([{"trade_date": "20261209", "close": 3500.0}])],
        ignore_index=True,
    )
    with pytest.raises(DataUnavailable):
        build_regime_snapshot(future_df, [0.55] * 40, 0.60, as_of=as_of)

    # load_breadth_series 使用 SQL <= 过滤时同样不得因 '-' < '0' 漏掉当年历史
    wh = Warehouse(tmp_path / f"breadth_{abs(hash(as_of))}.db")
    try:
        br_rows = [
            {"trade_date": d, "up_ratio": 0.55, "coverage": 1000, "source": "daily", "as_of": d}
            for d in dates
        ]
        wh.upsert_df("breadth", pd.DataFrame(br_rows), ("trade_date",))
        series = load_breadth_series(wh, end_date=as_of)
        assert len(series) == len(dates)
    finally:
        wh.close()

    # compute_features 接受当日 YYYYMMDD 行（stale=False）且自动屏蔽未来行，同时正确计算 listed_days
    stock_df = pd.DataFrame([
        {
            "trade_date": d, "ts_code": "000001.SZ", "list_date": "20100101",
            "open": 10.0, "high": 10.5, "low": 9.8,
            "close": 10.0 + i * 0.05, "vol": 100000.0, "amount": 2e8, "pct_chg": 0.5,
        }
        for i, d in enumerate(dates + ["20261209"])
    ])
    feat = compute_features(stock_df, as_of=as_of)["000001.SZ"]
    assert feat["stale"] is False
    assert feat["close"] == pytest.approx(10.0 + (len(dates) - 1) * 0.05)
    assert isinstance(feat["listed_days"], int) and feat["listed_days"] > 5000

    # common_eligible 的 data_gap ±1 日窗口不得因 ISO as_of 或连字符日期触发 fail-closed 误杀
    base_feat = {
        "stale": False, "is_st": False, "suspended": False,
        "is_limit_up": False, "is_one_word": False,
        "listed_days": 500, "amount_ma20": 2e8,
        "in_earnings_window": False, "in_unlock_window": False,
        "data_gap": "disclosure_unavailable",
        "earnings_ann_date": "2026-10-30",
    }
    ok_far, reason_far = common_eligible("000001.SZ", base_feat, as_of=as_of)
    assert ok_far is True and reason_far == "data_gap_fallback"

    near_feat = dict(base_feat, earnings_ann_date="2026-12-09")
    ok_near, reason_near = common_eligible("000001.SZ", near_feat, as_of=as_of)
    assert ok_near is False and reason_near == "event_window_fallback"


def test_platform_market_data_default_clock_intraday_contract(tmp_path):
    """契约：PlatformMarketDataAdapter.snapshot(today) 不传 as_of 时使用真实系统 ISO 时钟，
    盘中合成路径不得误报 future rows，且当日 breadth 不得被重复追加到 EMA。"""
    from datetime import datetime
    clock = SystemClock()
    today = clock.today()
    hist_dates = [
        d.strftime("%Y%m%d")
        for d in pd.bdate_range(end=pd.Timestamp(today) - pd.Timedelta(days=1), periods=64)
    ]

    wh = Warehouse(tmp_path / "intraday_contract.db")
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
            br_rows.append({"trade_date": d, "up_ratio": 0.40, "coverage": 1, "source": "daily", "as_of": d})
        wh.upsert_df("daily", pd.DataFrame(daily_rows), ("trade_date", "ts_code"))
        wh.upsert_df("daily_basic", pd.DataFrame(basic_rows), ("trade_date", "ts_code"))
        wh.upsert_df("index_daily", pd.DataFrame(idx_rows), ("trade_date", "ts_code"))
        wh.upsert_df("breadth", pd.DataFrame(br_rows), ("trade_date",))
        wh.upsert_df(
            "stock_basic",
            pd.DataFrame([{"ts_code": "000001.SZ", "name": "平安银行", "industry": "银行", "list_date": "19910403"}]),
            ("ts_code",),
        )

        class _Batch:
            def realtime_quotes(self, codes):
                if codes == ["sh000001"]:
                    return {"sh000001": {"date": today, "time": datetime.now().strftime("%H:%M:%S"), "price": 3360.0, "pre_close": 3340.0, "open": 3345.0, "high": 3370.0, "low": 3335.0}}
                return {
                    "000001.SZ": {
                        "date": today, "time": datetime.now().strftime("%H:%M:%S"), "name": "平安银行", "price": 12.0, "pre_close": 11.5,
                        "open": 11.6, "high": 12.1, "low": 11.5, "volume": 20000000, "amount": 2.4e8,
                    }
                }

        adapter = PlatformMarketDataAdapter(wh, batch_client=_Batch(), sync_missing=False, lookback_days=140)
        # 故意不传 as_of，强制走适配器默认的 datetime.now().isoformat(timespec="seconds")
        snap = adapter.snapshot(today)
        assert "T" in snap.as_of and "-" in snap.as_of[:10]
        assert snap.source == "realtime" and snap.is_intraday is True
        assert snap.index_state["data_complete"] is True

        # 校验当日 breadth (1.0) 只追加一次：历史 59 天 0.40 + 今日 1.0
        expected_ema10 = float(ema([0.40] * 59 + [1.0], span=10).iloc[-1])
        assert snap.index_state["snapshot"].breadth_ema10 == pytest.approx(expected_ema10, rel=1e-6)
    finally:
        wh.close()
