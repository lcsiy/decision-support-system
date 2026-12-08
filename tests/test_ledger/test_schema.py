import sqlite3

import pytest

from dss.ledger.db import init_db, transaction
from dss.ledger.schema import SCHEMA_VERSION


def test_schema_creates_expected_tables(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    names = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {
        "schema_version",
        "positions",
        "orders",
        "fills",
        "decisions",
        "equity_snapshots",
        "data_snapshots",
    } <= names
    version = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()["v"]
    assert version == SCHEMA_VERSION
    conn.close()


def test_schema_is_idempotent(tmp_path):
    path = tmp_path / "ledger.db"
    conn = init_db(path)
    conn.close()
    conn = init_db(path)
    rows = conn.execute("SELECT COUNT(*) AS n FROM schema_version").fetchone()["n"]
    assert rows == 1
    conn.close()


def test_foreign_key_enforced(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO fills(fill_id, order_id, ts_code, side, fill_price, fill_time, source, created_at) "
            "VALUES ('f1', 'missing-order', '000001.SZ', 'buy', 10, '2026-01-01', 'manual', '2026-01-01')"
        )
    conn.close()


def test_transaction_rolls_back(tmp_path):
    conn = init_db(tmp_path / "ledger.db")
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute(
                "INSERT INTO equity_snapshots(snapshot_date, equity, created_at) "
                "VALUES ('2026-01-01', 100, '2026-01-01')"
            )
            raise RuntimeError("boom")
    count = conn.execute("SELECT COUNT(*) AS n FROM equity_snapshots").fetchone()["n"]
    assert count == 0
    conn.close()


def test_v2_to_v3_migration_preserves_rows_and_allows_cross_sleeve(tmp_path):
    conn = sqlite3.connect(tmp_path / "legacy.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_version VALUES (2, '2026-01-01');
        CREATE TABLE positions (
            position_id TEXT PRIMARY KEY, ts_code TEXT NOT NULL, name TEXT,
            status TEXT NOT NULL DEFAULT 'open', entry_date TEXT, exit_date TEXT,
            entry_price REAL, exit_price REAL, quantity INTEGER, stop_price REAL,
            target_price REAL, highest_price REAL,
            hold_days_trading INTEGER NOT NULL DEFAULT 0,
            strategy_version TEXT, rule_version TEXT,
            legacy INTEGER NOT NULL DEFAULT 0, duplicate_of TEXT,
            missing_fill INTEGER NOT NULL DEFAULT 0, notes TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX ux_positions_open_ts_code
            ON positions(ts_code) WHERE status = 'open';
        INSERT INTO positions(
            position_id, ts_code, status, entry_date, entry_price, quantity,
            created_at, updated_at
        ) VALUES ('legacy-1', '000001.SZ', 'open', '20260102', 10.0, 100,
                  '2026-01-02', '2026-01-02');
        """
    )
    conn.commit()
    from dss.ledger.schema import SchemaMigrationRequired, apply_schema

    with pytest.raises(SchemaMigrationRequired):
        apply_schema(conn)
    apply_schema(conn, allow_migrate=True)
    row = conn.execute("SELECT * FROM positions WHERE position_id='legacy-1'").fetchone()
    assert row["strategy_id"] == "swing-legacy"
    assert row["sleeve_id"] == "swing-legacy"
    assert conn.execute(
        "SELECT MAX(version) AS v FROM schema_version"
    ).fetchone()["v"] == SCHEMA_VERSION

    conn.execute(
        "INSERT INTO positions(position_id, ts_code, strategy_id, sleeve_id, status, "
        "entry_date, entry_price, quantity, created_at, updated_at) "
        "VALUES ('new-1', '000001.SZ', 'momentum-daily-v1', 'momentum', 'open', "
        "'20260105', 10.0, 100, '2026-01-05', '2026-01-05')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO positions(position_id, ts_code, strategy_id, sleeve_id, status, "
            "entry_date, entry_price, quantity, created_at, updated_at) "
            "VALUES ('dup', '000001.SZ', 'momentum-daily-v1', 'momentum', 'open', "
            "'20260106', 10.0, 100, '2026-01-06', '2026-01-06')"
        )
    conn.close()
