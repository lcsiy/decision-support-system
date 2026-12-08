import sqlite3

import pytest

from dss.data_layer.data_status import DataUnavailable
from dss.domain.models import Trade
from dss.ledger.uow import UnitOfWork


def trade(tid, side, price, qty, fees=0.0, position_id="p1"):
    return Trade(
        trade_id=tid, position_id=position_id, strategy_id="momentum-daily-v1",
        sleeve_id="momentum", ts_code="000001.SZ", side=side, price=price,
        qty=qty, trade_date="20260105", fees=fees,
    )


def test_commit_derives_positions_cash_nav(tmp_path):
    uow = UnitOfWork(tmp_path / "uow.db", initial_cash=100000.0)
    with uow:
        uow.append_fill(trade("f1", "buy", 10.0, 1000, fees=5.0))
    positions = uow.positions()
    assert len(positions) == 1
    assert positions[0].qty == 1000
    assert positions[0].strategy_id == "momentum-daily-v1"
    assert uow.cash() == pytest.approx(100000.0 - 10005.0)
    assert uow.nav({"000001.SZ": 11.0}) == pytest.approx(89995.0 + 11000.0)
    with uow:
        uow.append_fill(trade("f2", "sell", 11.0, 400, fees=2.0))
    assert uow.positions()[0].qty == 600
    assert uow.cash() == pytest.approx(89995.0 + 4398.0)
    with uow:
        uow.append_fill(trade("f3", "sell", 11.0, 600, fees=3.0))
    assert uow.positions() == []
    assert uow.cash() == pytest.approx(89995.0 + 4398.0 + 6597.0)
    uow.close()


def test_rollback_leaves_no_partial_state(tmp_path):
    uow = UnitOfWork(tmp_path / "uow.db", initial_cash=100000.0)
    with pytest.raises(RuntimeError):
        with uow:
            uow.append_fill(trade("f1", "buy", 10.0, 1000))
            raise RuntimeError("boom")
    assert uow.positions() == []
    assert uow.fills() == []
    assert uow.cash() == pytest.approx(100000.0)
    uow.close()


def test_duplicate_fill_is_idempotent(tmp_path):
    uow = UnitOfWork(tmp_path / "uow.db", initial_cash=100000.0)
    with uow:
        uow.append_fill(trade("f1", "buy", 10.0, 1000))
    with uow:
        uow.append_fill(trade("f1", "buy", 10.0, 1000))
    assert len(uow.fills()) == 1
    assert uow.positions()[0].qty == 1000
    uow.close()


def test_nav_fails_closed_without_price(tmp_path):
    uow = UnitOfWork(tmp_path / "uow.db", initial_cash=100000.0)
    with uow:
        uow.append_fill(trade("f1", "buy", 10.0, 1000))
    with pytest.raises(DataUnavailable):
        uow.nav({})
    uow.close()


def test_concurrent_writer_gets_locked(tmp_path):
    path = tmp_path / "uow.db"
    first = UnitOfWork(path, initial_cash=100000.0)
    second = UnitOfWork(path, initial_cash=100000.0, timeout=0.05)
    first.__enter__()
    try:
        with pytest.raises(sqlite3.OperationalError):
            second.__enter__()
    finally:
        first.__exit__(None, None, None)
        first.close()
        second.close()
