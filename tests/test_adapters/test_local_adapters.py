from datetime import datetime

import pytest

from dss.adapters.notifier import CollectingNotifier, FeishuWebhookNotifier, FileNotifier
from dss.adapters.sim_broker import SimBroker
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.adapters.system import SystemClock, TradeCalendarAdapter
from dss.data_layer.data_status import DataUnavailable
from dss.data_layer.trading_calendar import TradeCalendar
from dss.domain.models import OrderIntent, Position, Trade


def trade(tid="t1", side="buy", price=10.0, qty=100, position_id="p1"):
    return Trade(
        trade_id=tid, position_id=position_id, strategy_id="momentum-daily-v1",
        sleeve_id="momentum", ts_code="000001.SZ", side=side, price=price,
        qty=qty, trade_date="20260105", fees=5.0,
    )


def test_sqlite_ledger_buy_sell_and_idempotency(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "ledger.db", initial_equity=100000.0)
    assert ledger.equity() == 100000.0
    assert ledger.positions() == []

    ledger.record_fill(trade())
    positions = ledger.positions()
    assert len(positions) == 1
    assert positions[0].position_id == "p1"
    assert positions[0].strategy_id == "momentum-daily-v1"
    assert positions[0].sleeve_id == "momentum"
    assert ledger.conn.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"] == 1

    ledger.record_fill(trade())
    assert ledger.conn.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"] == 1

    ledger.record_fill(trade(tid="t2", side="sell", price=11.0))
    assert ledger.positions() == []
    assert ledger.conn.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"] == 2


def test_sqlite_ledger_equity_from_snapshot(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "ledger.db", initial_equity=100000.0)
    ledger.conn.execute(
        "INSERT INTO equity_snapshots(snapshot_date, equity, created_at) VALUES (?,?,?)",
        ("20260105", 101234.0, "2026-01-05T15:00:00"),
    )
    ledger.conn.commit()
    assert ledger.equity() == 101234.0


def test_sqlite_ledger_equity_fails_closed(tmp_path):
    ledger = SqliteLedgerAdapter(tmp_path / "ledger.db")
    with pytest.raises(DataUnavailable):
        ledger.equity()


def test_sim_broker_records_orders():
    broker = SimBroker()
    intent = OrderIntent(
        intent_id="i1", strategy_id="momentum-daily-v1", sleeve_id="momentum",
        ts_code="000001.SZ", side="buy", qty=100, price=10.0, as_of="20260105",
    )
    order_id = broker.submit(intent)
    assert order_id == "sim-i1"
    assert broker.orders["sim-i1"] is intent
    assert broker.cancel(order_id)
    assert broker.cancel("missing") is False


def test_clock_and_calendar_adapter():
    clock = SystemClock()
    assert len(clock.today()) == 8
    assert "T" in clock.now_iso()
    cal = TradeCalendarAdapter(TradeCalendar(days={
        "20260102": True, "20260105": True, "20260106": True,
    }))
    assert cal.is_open("20260105") is True
    assert cal.prev_open("20260106") == "20260105"
    assert cal.next_open("20260102") == "20260105"


def test_notifiers(tmp_path):
    collecting = CollectingNotifier()
    assert collecting.send("hello") is True
    assert collecting.messages == ["hello"]

    file_notifier = FileNotifier(tmp_path / "notifier.txt")
    assert file_notifier.send("line") is True
    assert "line" in file_notifier.path.read_text(encoding="utf-8")

    calls = {}
    def sender(url, payload):
        calls["url"] = url
        calls["payload"] = payload
        return True

    feishu = FeishuWebhookNotifier(webhook_url="https://example.invalid/hook", sender=sender)
    assert feishu.send("report") is True
    assert calls["payload"]["content"]["text"] == "report"

    with pytest.raises(ValueError):
        FeishuWebhookNotifier(webhook_url="").send("x")
