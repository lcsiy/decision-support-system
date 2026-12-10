"""UnitOfWork：单事务追加成交，持仓/现金/NAV 从 fills 派生。

- SQLite WAL + BEGIN IMMEDIATE；异常回滚，不留半条成交。
- fills 是事实源；positions/quantity 是派生结果。
- 同一 fill_id 幂等，重试不重复记账。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from dss.data_layer.data_status import DataUnavailable
from dss.domain.models import Position, PositionStatus, Trade
from dss.ledger.schema import apply_schema


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class UnitOfWork:
    def __init__(
        self,
        path: str | Path = ":memory:",
        initial_cash: float = 0.0,
        timeout: float = 30.0,
    ):
        self.path = str(path)
        self.initial_cash = float(initial_cash)
        self.conn = sqlite3.connect(self.path, timeout=timeout, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        apply_schema(self.conn)
        self._in_tx = False

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "UnitOfWork":
        if self._in_tx:
            raise RuntimeError("UnitOfWork 不可重入")
        self.conn.execute("BEGIN IMMEDIATE")
        self._in_tx = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self._in_tx = False

    def append_fill(self, trade: Trade) -> None:
        if not self._in_tx:
            raise RuntimeError("append_fill 必须在 UnitOfWork 事务内")
        existing = self.conn.execute(
            "SELECT 1 FROM fills WHERE fill_id = ? LIMIT 1", (trade.trade_id,)
        ).fetchone()
        if existing:
            return

        position_id = trade.position_id or f"pos-{trade.ts_code}-{trade.strategy_id}"
        row = self.conn.execute(
            "SELECT * FROM positions WHERE position_id = ?", (position_id,)
        ).fetchone()
        if trade.side == "buy":
            if row is None:
                self.conn.execute(
                    """
                    INSERT INTO positions(
                        position_id, ts_code, strategy_id, sleeve_id, status,
                        entry_date, entry_price, quantity, highest_price,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        position_id, trade.ts_code, trade.strategy_id, trade.sleeve_id,
                        trade.trade_date, trade.price, trade.qty, trade.price, _now(), _now(),
                    ),
                )
            else:
                old_qty = int(row["quantity"] or 0)
                new_qty = old_qty + int(trade.qty)
                avg = (
                    (old_qty * float(row["entry_price"] or 0)) + (trade.qty * trade.price)
                ) / new_qty
                self.conn.execute(
                    "UPDATE positions SET quantity = ?, entry_price = ?, updated_at = ? "
                    "WHERE position_id = ?",
                    (new_qty, avg, _now(), position_id),
                )
        else:
            if row is None:
                raise ValueError(f"卖出仓位不存在: {position_id}")
            old_qty = int(row["quantity"] or 0)
            new_qty = old_qty - int(trade.qty)
            if new_qty < 0:
                raise ValueError("卖出数量超过持仓")
            if new_qty == 0:
                self.conn.execute(
                    "UPDATE positions SET status = 'closed', quantity = 0, "
                    "exit_date = ?, exit_price = ?, updated_at = ? WHERE position_id = ?",
                    (trade.trade_date, trade.price, _now(), position_id),
                )
            else:
                self.conn.execute(
                    "UPDATE positions SET quantity = ?, updated_at = ? WHERE position_id = ?",
                    (new_qty, _now(), position_id),
                )

        order_id = f"uow-{trade.trade_id}"
        self.conn.execute(
            """
            INSERT OR IGNORE INTO orders(
                order_id, position_id, ts_code, strategy_id, sleeve_id, client_order_id,
                side, status, decision_price, order_price, order_qty, cum_qty,
                leaves_qty, avg_px, order_time, reason, rule_version, data_as_of,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'filled', ?, ?, ?, ?, 0, ?, ?, 'uow', 'v3', ?, ?, ?)
            """,
            (
                order_id, position_id, trade.ts_code, trade.strategy_id, trade.sleeve_id,
                order_id, trade.side, trade.price, trade.price, trade.qty, trade.qty,
                trade.price, trade.trade_date, trade.trade_date, _now(), _now(),
            ),
        )
        self.conn.execute(
            """
            INSERT INTO fills(
                fill_id, order_id, position_id, ts_code, strategy_id, sleeve_id,
                client_order_id, side, fill_price, fill_qty, fees, slippage,
                fill_time, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'uow', ?)
            """,
            (
                trade.trade_id, order_id, position_id, trade.ts_code,
                trade.strategy_id, trade.sleeve_id, order_id, trade.side,
                trade.price, trade.qty, trade.fees, trade.slippage,
                trade.trade_date, _now(),
            ),
        )

    def positions(self) -> List[Position]:
        rows = self.conn.execute(
            "SELECT * FROM positions WHERE status = 'open' AND quantity > 0 "
            "ORDER BY entry_date, position_id"
        ).fetchall()
        return [
            Position(
                position_id=row["position_id"],
                strategy_id=row["strategy_id"],
                sleeve_id=row["sleeve_id"],
                ts_code=row["ts_code"],
                qty=int(row["quantity"]),
                entry_price=float(row["entry_price"]),
                entry_date=str(row["entry_date"]),
                stop_price=float(row["stop_price"]) if row["stop_price"] is not None else None,
                highest_price=float(row["highest_price"]) if row["highest_price"] is not None else None,
                status=PositionStatus.OPEN,
            )
            for row in rows
        ]

    def fills(self) -> List[Dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM fills ORDER BY fill_time, fill_id"
            ).fetchall()
        ]

    def cash(self) -> float:
        row = self.conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN side = 'buy' THEN fill_price * fill_qty + fees ELSE 0 END), 0) AS buys,
              COALESCE(SUM(CASE WHEN side = 'sell' THEN fill_price * fill_qty - fees ELSE 0 END), 0) AS sells
            FROM fills
            """
        ).fetchone()
        return self.initial_cash - float(row["buys"]) + float(row["sells"])

    def nav(self, prices: Dict[str, float]) -> float:
        total = self.cash()
        for position in self.positions():
            price = prices.get(position.ts_code)
            if price is None or float(price) <= 0:
                raise DataUnavailable(
                    "position", f"{position.ts_code} 缺少有效价格，无法计算 NAV"
                )
            total += position.qty * float(price)
        return total
