"""订单/成交状态机与持仓生命周期。

- 决策与成交分离：order.status 从 decision → partial → filled。
- 成交写入 fills，持仓由 open_position/close_position 管理。
- T+1 校验与唯一 open 仓位约束（schema 部分唯一索引）。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from dss.data_layer.trading_calendar import TradeCalendar, normalize_date


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def create_order(
    conn: sqlite3.Connection,
    ts_code: str,
    side: str,
    decision_price: float,
    order_qty: int,
    *,
    position_id: Optional[str] = None,
    strategy_id: str = "swing-legacy",
    sleeve_id: str = "swing-legacy",
    reason: str = "",
    rule_version: str = "",
    data_as_of: str = "",
    order_time: Optional[str] = None,
    client_order_id: Optional[str] = None,
) -> str:
    side = side.lower()
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy/sell")
    if order_qty <= 0 or decision_price <= 0:
        raise ValueError("order_qty/decision_price 必须>0")

    order_id = client_order_id or _id("ord")
    now = _now()
    conn.execute(
        """
        INSERT OR IGNORE INTO orders(
            order_id, position_id, ts_code, strategy_id, sleeve_id, client_order_id,
            side, status, decision_price, order_price, order_qty, cum_qty, leaves_qty,
            order_time, reason, rule_version, data_as_of, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'decision', ?, NULL, ?, 0, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id, position_id, ts_code, strategy_id, sleeve_id, client_order_id,
            side, float(decision_price), int(order_qty), int(order_qty),
            order_time or now, reason, rule_version, data_as_of, now, now,
        ),
    )
    return order_id


def record_fill(
    conn: sqlite3.Connection,
    order_id: str,
    fill_price: float,
    fill_qty: int,
    *,
    fees: float = 0.0,
    slippage: float = 0.0,
    source: str = "manual",
    fill_time: Optional[str] = None,
    client_fill_id: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        raise ValueError(f"订单不存在: {order_id}")
    if fill_qty <= 0 or fill_price <= 0:
        raise ValueError("fill_qty/fill_price 必须>0")

    existing = conn.execute(
        "SELECT COALESCE(SUM(fill_qty),0) AS qty, COUNT(*) AS n FROM fills WHERE order_id = ?",
        (order_id,),
    ).fetchone()
    filled_before = int(existing["qty"] or 0)
    fill_id = client_fill_id or f"{order_id}-fill-{int(existing['n']) + 1}"
    now = _now()

    conn.execute(
        """
        INSERT OR IGNORE INTO fills(
            fill_id, order_id, position_id, ts_code, strategy_id, sleeve_id,
            client_order_id, side, fill_price, fill_qty, fees, slippage,
            fill_time, source, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fill_id, order_id, order["position_id"], order["ts_code"],
            order["strategy_id"], order["sleeve_id"], order["client_order_id"],
            order["side"], float(fill_price), int(fill_qty), float(fees), float(slippage),
            fill_time or now, source, now,
        ),
    )

    filled_after = filled_before + int(fill_qty)
    order_qty = int(order["order_qty"] or 0)
    status = "filled" if order_qty > 0 and filled_after >= order_qty else "partial"
    avg_row = conn.execute(
        "SELECT COALESCE(SUM(fill_price * fill_qty),0) AS notional, "
        "COALESCE(SUM(fill_qty),0) AS qty FROM fills WHERE order_id = ?",
        (order_id,),
    ).fetchone()
    avg_px = (float(avg_row["notional"]) / float(avg_row["qty"])) if avg_row["qty"] else None
    conn.execute(
        """
        UPDATE orders
           SET status = ?, order_price = COALESCE(order_price, ?),
               cum_qty = ?, leaves_qty = MAX(0, order_qty - ?), avg_px = ?,
               updated_at = ?
         WHERE order_id = ?
        """,
        (status, float(fill_price), filled_after, filled_after, avg_px, now, order_id),
    )
    if commit:
        conn.commit()
    return {
        "order_id": order_id,
        "fill_id": fill_id,
        "status": status,
        "filled_before": filled_before,
        "filled_after": filled_after,
        "order_qty": order_qty,
    }


def order_with_fills(conn: sqlite3.Connection, order_id: str) -> Dict[str, Any]:
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        raise ValueError(f"订单不存在: {order_id}")
    fills = conn.execute("SELECT * FROM fills WHERE order_id = ? ORDER BY fill_time, fill_id", (order_id,)).fetchall()
    return {"order": dict(order), "fills": [dict(f) for f in fills]}


def open_position(
    conn: sqlite3.Connection,
    ts_code: str,
    entry_date: str,
    entry_price: float,
    qty: int,
    *,
    stop_price: Optional[float] = None,
    target_price: Optional[float] = None,
    commit: bool = True,
    position_id: Optional[str] = None,
    strategy_id: str = "swing-legacy",
    sleeve_id: str = "swing-legacy",
    rule_version: str = "",
    strategy_version: Optional[str] = None,
) -> str:
    if entry_price <= 0 or qty <= 0:
        raise ValueError("entry_price/qty 必须>0")
    pid = position_id or _id("pos")
    now = _now()
    conn.execute(
        """
        INSERT INTO positions(
            position_id, ts_code, strategy_id, sleeve_id, status,
            entry_date, entry_price, quantity,
            stop_price, target_price, highest_price, hold_days_trading,
            strategy_version, rule_version, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
        """,
        (
            pid, ts_code, strategy_id, sleeve_id,
            normalize_date(entry_date), float(entry_price), int(qty),
            stop_price, target_price, float(entry_price), strategy_version, rule_version, now, now,
        ),
    )
    if commit:
        conn.commit()
    return pid


def close_position(
    conn: sqlite3.Connection,
    position_id: str,
    exit_date: str,
    exit_price: float,
    *,
    hold_days_trading: Optional[int] = None,
    commit: bool = True,
) -> None:
    now = _now()
    conn.execute(
        """
        UPDATE positions
           SET status = 'closed', exit_date = ?, exit_price = ?,
               hold_days_trading = COALESCE(?, hold_days_trading), updated_at = ?
         WHERE position_id = ? AND status = 'open'
        """,
        (normalize_date(exit_date), float(exit_price), hold_days_trading, now, position_id),
    )
    if commit:
        conn.commit()


def can_sell_position(
    conn: sqlite3.Connection,
    position_id: str,
    trade_date: str,
    calendar: Optional[TradeCalendar] = None,
) -> tuple:
    row = conn.execute("SELECT * FROM positions WHERE position_id = ?", (position_id,)).fetchone()
    if row is None:
        return False, "仓位不存在"
    if row["status"] != "open":
        return False, "仓位非 open"
    entry = str(row["entry_date"] or "")
    current = normalize_date(trade_date)
    if calendar is not None:
        try:
            held = calendar.trading_days_held(entry, current)
        except Exception as exc:  # noqa: BLE001
            return False, f"交易日历错误: {exc}"
        if held < 1:
            return False, "T+1 限制"
        return True, ""
    if entry >= current:
        return False, "T+1 限制"
    return True, ""
