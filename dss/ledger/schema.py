"""SQLite 账本 schema（v3：策略/sleeve 归属）。"""

from __future__ import annotations

import os
import sqlite3
from typing import Optional

SCHEMA_VERSION = 3


class SchemaMigrationRequired(RuntimeError):
    """旧库需要 v3 迁移，但未显式授权。"""

DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    position_id TEXT PRIMARY KEY,
    ts_code TEXT NOT NULL,
    name TEXT,
    strategy_id TEXT NOT NULL DEFAULT 'swing-legacy',
    sleeve_id TEXT NOT NULL DEFAULT 'swing-legacy',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed', 'cancelled')),
    entry_date TEXT,
    exit_date TEXT,
    entry_price REAL,
    exit_price REAL,
    quantity INTEGER,
    stop_price REAL,
    target_price REAL,
    highest_price REAL,
    hold_days_trading INTEGER NOT NULL DEFAULT 0,
    strategy_version TEXT,
    rule_version TEXT,
    legacy INTEGER NOT NULL DEFAULT 0,
    duplicate_of TEXT,
    missing_fill INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_positions_ts_code ON positions(ts_code);
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    position_id TEXT,
    ts_code TEXT NOT NULL,
    strategy_id TEXT NOT NULL DEFAULT 'swing-legacy',
    sleeve_id TEXT NOT NULL DEFAULT 'swing-legacy',
    client_order_id TEXT,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    status TEXT NOT NULL CHECK (
        status IN ('decision', 'ordered', 'partial', 'filled', 'cancelled', 'rejected')
    ),
    decision_price REAL,
    order_price REAL,
    order_qty INTEGER,
    cum_qty INTEGER NOT NULL DEFAULT 0,
    leaves_qty INTEGER,
    avg_px REAL,
    order_time TEXT,
    reason TEXT,
    rule_version TEXT,
    data_as_of TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (position_id) REFERENCES positions(position_id)
);
CREATE INDEX IF NOT EXISTS idx_orders_position ON orders(position_id);
CREATE INDEX IF NOT EXISTS idx_orders_ts_code ON orders(ts_code);

CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    position_id TEXT,
    ts_code TEXT NOT NULL,
    strategy_id TEXT NOT NULL DEFAULT 'swing-legacy',
    sleeve_id TEXT NOT NULL DEFAULT 'swing-legacy',
    client_order_id TEXT,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    fill_price REAL NOT NULL,
    fill_qty INTEGER,
    fees REAL NOT NULL DEFAULT 0,
    slippage REAL NOT NULL DEFAULT 0,
    fill_time TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (position_id) REFERENCES positions(position_id)
);
CREATE INDEX IF NOT EXISTS idx_fills_position ON fills(position_id);
CREATE INDEX IF NOT EXISTS idx_fills_order ON fills(order_id);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL,
    ts_code TEXT,
    strategy_id TEXT NOT NULL DEFAULT 'swing-legacy',
    sleeve_id TEXT NOT NULL DEFAULT 'swing-legacy',
    action TEXT NOT NULL,
    rule_version TEXT,
    data_as_of TEXT,
    inputs_json TEXT,
    outputs_json TEXT,
    llm_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_trade_date ON decisions(trade_date);
CREATE INDEX IF NOT EXISTS idx_decisions_ts_code ON decisions(ts_code);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    snapshot_date TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL DEFAULT '',
    sleeve_id TEXT NOT NULL DEFAULT '',
    equity REAL NOT NULL,
    cash REAL,
    gross_exposure REAL,
    net_exposure REAL,
    realized_pnl REAL,
    unrealized_pnl REAL,
    benchmark_close REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_signals (
    trade_date TEXT NOT NULL, strategy_id TEXT NOT NULL, ts_code TEXT NOT NULL,
    PRIMARY KEY (trade_date, strategy_id, ts_code)
);
CREATE TABLE IF NOT EXISTS risk_events (
    id INTEGER PRIMARY KEY, action TEXT NOT NULL, reason TEXT NOT NULL,
    trade_date TEXT NOT NULL, sell_rowid INTEGER, equity REAL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS position_adjustments (
    position_id TEXT NOT NULL, trade_date TEXT NOT NULL, ratio REAL NOT NULL,
    PRIMARY KEY(position_id,trade_date)
);
CREATE TABLE IF NOT EXISTS daily_marks (
    trade_date TEXT NOT NULL, position_id TEXT NOT NULL, mark REAL NOT NULL, stale INTEGER NOT NULL,
    PRIMARY KEY (trade_date, position_id)
);
CREATE TABLE IF NOT EXISTS strategy_pnl (
    trade_date TEXT NOT NULL, strategy_id TEXT NOT NULL, net_pnl REAL NOT NULL, budget REAL NOT NULL,
    PRIMARY KEY (trade_date, strategy_id)
);
CREATE TABLE IF NOT EXISTS performance_versions (
    run_id TEXT PRIMARY KEY, first_date TEXT NOT NULL, definition TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS performance_sessions (
    trade_date TEXT NOT NULL, kind TEXT NOT NULL, run_id TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY (trade_date,kind),
    FOREIGN KEY (run_id) REFERENCES performance_versions(run_id)
);
CREATE TABLE IF NOT EXISTS data_snapshots (
    as_of TEXT PRIMARY KEY,
    trade_date TEXT,
    source TEXT,
    adjustment TEXT,
    is_intraday INTEGER,
    payload_json TEXT,
    created_at TEXT NOT NULL
);
"""

# v2 -> v3 增量列；旧库通过 ALTER TABLE 补齐，不重建/不丢数据
_V3_COLUMNS = {
    "positions": {
        "strategy_version": "TEXT",
        "strategy_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "sleeve_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
    },
    "orders": {
        "strategy_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "sleeve_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "client_order_id": "TEXT",
        "cum_qty": "INTEGER NOT NULL DEFAULT 0",
        "leaves_qty": "INTEGER",
        "avg_px": "REAL",
    },
    "fills": {
        "strategy_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "sleeve_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "client_order_id": "TEXT",
    },
    "decisions": {
        "strategy_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
        "sleeve_id": "TEXT NOT NULL DEFAULT 'swing-legacy'",
    },
    "equity_snapshots": {
        "strategy_id": "TEXT NOT NULL DEFAULT ''",
        "sleeve_id": "TEXT NOT NULL DEFAULT ''",
    },
}


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _ensure_columns(conn: sqlite3.Connection) -> None:
    for table, columns in _V3_COLUMNS.items():
        existing = _columns(conn, table)
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {ddl}')


def _current_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if not exists:
        return 0
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _migration_allowed() -> bool:
    return os.getenv("DSS_ALLOW_SCHEMA_MIGRATION", "0").strip().lower() in ("1", "true", "yes")


def apply_schema(
    conn: sqlite3.Connection,
    allow_migrate: Optional[bool] = None,
) -> None:
    """创建缺失的表/列/索引，并记录 schema 版本（幂等、非破坏）。

    旧库（v2）迁移必须显式授权：``allow_migrate=True`` 或环境变量
    ``DSS_ALLOW_SCHEMA_MIGRATION=1``；否则 fail-closed，避免无备份改生产库。
    """
    current = _current_version(conn)
    allowed = _migration_allowed() if allow_migrate is None else bool(allow_migrate)
    if 0 < current < SCHEMA_VERSION and not allowed:
        raise SchemaMigrationRequired(
            f"账本 schema v{current} 需要迁移到 v{SCHEMA_VERSION}；"
            "请先备份并设置 DSS_ALLOW_SCHEMA_MIGRATION=1 或传入 allow_migrate=True"
        )

    conn.executescript(DDL)
    _ensure_columns(conn)
    # 列补齐后再建 v3 索引：旧库 ALTER 前不能引用新列
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_orders_client_order_id "
        "ON orders(client_order_id) WHERE client_order_id IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_fills_strategy ON fills(strategy_id, sleeve_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_decisions_strategy ON decisions(strategy_id, sleeve_id)"
    )
    # v2 的唯一索引只按 ts_code，会阻止不同 sleeve 同票；迁移到复合索引
    conn.execute("DROP INDEX IF EXISTS ux_positions_open_ts_code")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_positions_open_key "
        "ON positions(ts_code, strategy_id, sleeve_id) WHERE status = 'open'"
    )
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    current = row[0] if row and row[0] is not None else 0
    if int(current) < SCHEMA_VERSION:
        conn.execute(
            "INSERT OR REPLACE INTO schema_version(version, applied_at) "
            "VALUES (?, datetime('now'))",
            (SCHEMA_VERSION,),
        )
    conn.commit()
