import pytest

from dss.domain.models import Trade
from dss.ledger.db import init_db
from dss.ledger.fees import fees_by_strategy
from dss.ledger.subledger import SleeveSubledger


def trade(sid, sleeve, side, price, qty, fees=0.0, pid="p1"):
    return Trade(
        trade_id=f"{sleeve}-{side}-{qty}", position_id=pid, strategy_id=sid,
        sleeve_id=sleeve, ts_code="000001.SZ", side=side, price=price,
        qty=qty, trade_date="20260105", fees=fees,
    )


def test_sleeve_a_sell_does_not_affect_sleeve_b():
    ledger = SleeveSubledger({"momentum": 100_000, "oversold": 50_000})
    ledger.apply_fill(trade("m", "momentum", "buy", 10, 1000, fees=5))
    ledger.apply_fill(trade("o", "oversold", "buy", 10, 500, fees=3, pid="p2"))
    assert ledger.cash("momentum") == pytest.approx(89_995)
    assert ledger.cash("oversold") == pytest.approx(44_997)

    ledger.apply_fill(trade("m", "momentum", "sell", 11, 1000, fees=6))
    assert ledger.positions("momentum") == []
    assert len(ledger.positions("oversold")) == 1
    assert ledger.cash("oversold") == pytest.approx(44_997)
    navs = ledger.nav({"000001.SZ": 11})
    assert navs["momentum"] == pytest.approx(89_995 + 11_000 - 6)
    assert navs["oversold"] == pytest.approx(44_997 + 5_500)


def test_fees_by_strategy_sums_to_account_total(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    for pid, sid, sleeve, side, fees, slip in [
        ("p1", "momentum-daily-v1", "momentum", "buy", 5, 1),
        ("p1", "momentum-daily-v1", "momentum", "sell", 6, 2),
        ("p2", "oversold-reversal-v1", "oversold", "buy", 3, 1),
    ]:
        conn.execute(
            "INSERT INTO orders(order_id, ts_code, strategy_id, sleeve_id, side, status, created_at, updated_at) "
            "VALUES (?, '000001.SZ', ?, ?, ?, 'filled', 'x', 'x')",
            (f"o-{pid}-{side}", sid, sleeve, side),
        )
        conn.execute(
            "INSERT INTO fills(fill_id, order_id, ts_code, strategy_id, sleeve_id, side, "
            "fill_price, fill_qty, fees, slippage, fill_time, source, created_at) "
            "VALUES (?, ?, '000001.SZ', ?, ?, ?, 10, 100, ?, ?, '20260105', 'test', 'x')",
            (f"f-{pid}-{side}", f"o-{pid}-{side}", sid, sleeve, side, fees, slip),
        )
    conn.commit()
    result = fees_by_strategy(conn)
    assert result["by_strategy"]["momentum-daily-v1"]["fees"] == 11
    assert result["by_strategy"]["oversold-reversal-v1"]["fees"] == 3
    account_total = conn.execute("SELECT SUM(fees) AS f FROM fills").fetchone()["f"]
    assert result["total"]["fees"] == pytest.approx(account_total)
    conn.close()
