from dss.ledger.db import init_db
from dss.ledger.legacy_import import import_legacy_trades, validate_import


def trade(ts_code, buy_date, buy_price, sell_date, sell_price, pnl_pct, reason="LLM_TIE"):
    return {
        "ts_code": ts_code,
        "name": ts_code,
        "buy_date": buy_date,
        "buy_price": buy_price,
        "sell_date": sell_date,
        "sell_price": sell_price,
        "sell_reason": reason,
        "sell_confidence": 80.0,
        "hold_days": 4,
        "pnl_pct": pnl_pct,
        "buy_composite_score": 90.0,
        "buy_factors": {},
        "highest_reached": buy_price,
    }


def test_import_flags_duplicates_and_missing(tmp_path):
    history = [
        trade("000048.SZ", "20260815", 23.70, "20260820", 22.23, -6.20),
        trade("000048.SZ", "20260815", 23.70, "20260821", 22.37, -5.61),
        trade("000400.SZ", "20260723", 21.712, "20260730", 22.96, 5.75),
    ]
    reconstructed = [
        trade("605338.SH", "20261104", 20.35, "20261117", 21.83, 7.27, reason="RECONSTRUCTED"),
    ]

    conn = init_db(tmp_path / "ledger.db")
    stats = import_legacy_trades(conn, history, reconstructed)
    assert stats["raw_count"] == 3
    assert stats["reconstructed_count"] == 1
    assert stats["duplicate_count"] == 1

    v = validate_import(conn)
    assert v["legacy_positions"] == 4
    assert v["duplicates"] == 1
    assert v["effective_positions"] == 3
    assert v["missing_fill"] == 1
    # 有效三笔：-5.61 + 5.75 + 7.27
    assert round(v["sum_pnl_pct"], 2) == 7.41
    conn.close()


def test_import_is_idempotent(tmp_path):
    history = [trade("000400.SZ", "20260723", 21.712, "20260730", 22.96, 5.75)]
    conn = init_db(tmp_path / "ledger.db")
    import_legacy_trades(conn, history)
    import_legacy_trades(conn, history)
    count = conn.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"]
    fills = conn.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"]
    assert count == 1
    assert fills == 2
    conn.close()
