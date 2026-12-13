"""本地批量数据仓（SQLite WAL）。

用于存放按 trade_date/period 批量获取的全市场数据，回测/信号从本地读，
不逐股/逐 bar 调 Tushare。
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Sequence

import pandas as pd

_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe(name: str) -> str:
    if not _SAFE.match(name):
        raise ValueError(f"非法 SQL 标识符: {name}")
    return name


class Warehouse:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            self.conn.execute("PRAGMA journal_mode = DELETE")
        self.conn.execute("PRAGMA synchronous = NORMAL")

    @classmethod
    def read_only(cls, path):
        warehouse = cls.__new__(cls)
        warehouse.path = Path(path)
        warehouse.conn = sqlite3.connect(warehouse.path.resolve().as_uri() + "?mode=ro", uri=True)
        warehouse.conn.row_factory = sqlite3.Row
        return warehouse

    def close(self) -> None:
        self.conn.close()

    def upsert_df(
        self,
        table: str,
        df: pd.DataFrame,
        key_cols: Sequence[str],
    ) -> int:
        """幂等写入：按 key_cols 唯一索引 INSERT OR REPLACE。"""
        table = _safe(table)
        if df is None or df.empty:
            return 0
        for col in key_cols:
            if col not in df.columns:
                raise ValueError(f"{table} 缺少主键列 {col}")
        frame = df.copy()
        frame = frame.where(pd.notna(frame), None)
        tmp = f"_tmp_{table}_{uuid.uuid4().hex[:8]}"
        frame.to_sql(tmp, self.conn, if_exists="replace", index=False)

        cols = [str(c) for c in frame.columns]
        col_sql = ", ".join(f'"{_safe(c)}"' for c in cols)
        self.conn.execute(
            f'CREATE TABLE IF NOT EXISTS "{table}" AS SELECT {col_sql} FROM "{tmp}" WHERE 0'
        )
        idx_name = f"ux_{table}_{'_'.join(key_cols)}"
        idx_cols = ", ".join('"' + _safe(c) + '"' for c in key_cols)
        self.conn.execute(
            f'CREATE UNIQUE INDEX IF NOT EXISTS "{_safe(idx_name)}" '
            f'ON "{table}" ({idx_cols})'
        )
        self.conn.execute(
            f'INSERT OR REPLACE INTO "{table}" ({col_sql}) SELECT {col_sql} FROM "{tmp}"'
        )
        self.conn.execute(f'DROP TABLE "{tmp}"')
        self.conn.commit()
        return int(len(frame))

    def read_df(
        self,
        table: str,
        where: Optional[str] = None,
        params: Iterable = (),
    ) -> pd.DataFrame:
        table = _safe(table)
        sql = f'SELECT * FROM "{table}"'
        if where:
            sql += f" WHERE {where}"
        return pd.read_sql_query(sql, self.conn, params=tuple(params))

    def read_daily(
        self,
        codes: Optional[Sequence[str]] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        table: str = "daily",
    ) -> pd.DataFrame:
        """回测只读本地日线：按代码集合 + 日期区间一次读出，不访问 Tushare。"""
        table = _safe(table)
        clauses = []
        params = []
        if codes:
            placeholders = ",".join("?" for _ in codes)
            clauses.append(f'"ts_code" IN ({placeholders})')
            params.extend(str(c) for c in codes)
        if start_date:
            clauses.append('"trade_date" >= ?')
            params.append(str(start_date))
        if end_date:
            clauses.append('"trade_date" <= ?')
            params.append(str(end_date))
        where = " AND ".join(clauses) if clauses else None
        df = self.read_df(table, where, tuple(params))
        if not df.empty and "trade_date" in df.columns:
            df = df.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        return df

    def has(self, table: str, date_col: str, value: str) -> bool:
        table = _safe(table)
        date_col = _safe(date_col)
        exists = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return False
        row = self.conn.execute(
            f'SELECT 1 FROM "{table}" WHERE "{date_col}" = ? LIMIT 1', (str(value),)
        ).fetchone()
        return row is not None

    def write_data_status(self, status) -> None:
        payload = status.to_dict() if hasattr(status, "to_dict") else dict(status)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS data_status (
                dataset TEXT, as_of TEXT, source TEXT, is_stale INTEGER,
                coverage INTEGER, data_gap TEXT, fallback_allowed INTEGER,
                detail TEXT, checked_at TEXT,
                PRIMARY KEY (dataset, as_of, checked_at)
            )
            """
        )
        import json

        self.conn.execute(
            "INSERT OR REPLACE INTO data_status VALUES (?,?,?,?,?,?,?,?,?)",
            (
                payload.get("dataset"), payload.get("as_of"), payload.get("source"),
                int(bool(payload.get("is_stale"))), payload.get("coverage"),
                payload.get("data_gap"), int(bool(payload.get("fallback_allowed"))),
                json.dumps(payload.get("detail", {}), ensure_ascii=False),
                payload.get("checked_at") or datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()
