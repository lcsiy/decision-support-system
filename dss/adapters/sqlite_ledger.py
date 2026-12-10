"""SQLite 账本适配器：LedgerPort 的本地实现。

v2 schema 没有 strategy_id/sleeve_id 列时，legacy 记录归入 swing-legacy；
v3 迁移后自动读取真实列。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from dss.config import Config
from dss.data_layer.data_status import DataUnavailable
from dss.domain.models import Position, PositionStatus, Trade
from dss.ledger.db import connect
from dss.ledger.execution import (
    close_position,
    create_order,
    open_position,
    record_fill,
)
from dss.ledger.schema import apply_schema


class SqliteLedgerAdapter:
    def __init__(self, db_path: Optional[str] = None, initial_equity: Optional[float] = None):
        self.db_path = str(db_path or Config.DB_PATH)
        self.initial_equity = initial_equity
        self.conn = connect(self.db_path)
        apply_schema(self.conn)

    def close(self) -> None:
        self.conn.close()

    def record_fill(
        self,
        trade: Trade,
        *,
        stop_price: Optional[float] = None,
        target_price: Optional[float] = None,
        reason: str = "",
        hold_days_trading: Optional[int] = None,
    ) -> None:
        existing = self.conn.execute(
            "SELECT 1 FROM fills WHERE fill_id = ? LIMIT 1", (trade.trade_id,)
        ).fetchone()
        if existing:
            return

        order_id = f"ord-{trade.trade_id}"
        if trade.side == "buy":
            row = self.conn.execute(
                "SELECT 1 FROM positions WHERE position_id = ? LIMIT 1",
                (trade.position_id,),
            ).fetchone()
            if not row:
                open_position(
                    self.conn, trade.ts_code, trade.trade_date, trade.price, trade.qty,
                    stop_price=stop_price,
                    target_price=target_price,
                    position_id=trade.position_id,
                    strategy_id=trade.strategy_id,
                    sleeve_id=trade.sleeve_id,
                    rule_version=f"platform:{trade.strategy_id}:{trade.sleeve_id}",
                )
        else:
            close_position(
                self.conn, trade.position_id, trade.trade_date, trade.price,
                hold_days_trading=hold_days_trading,
            )

        create_order(
            self.conn,
            trade.ts_code,
            trade.side,
            trade.price,
            trade.qty,
            position_id=trade.position_id,
            strategy_id=trade.strategy_id,
            sleeve_id=trade.sleeve_id,
            reason=reason or f"platform:{trade.strategy_id}/{trade.sleeve_id}",
            rule_version="platform",
            data_as_of=trade.trade_date,
            client_order_id=order_id,
        )
        record_fill(
            self.conn,
            order_id,
            trade.price,
            trade.qty,
            fees=trade.fees,
            slippage=trade.slippage,
            source="platform",
            fill_time=trade.trade_date,
            client_fill_id=trade.trade_id,
        )

    def positions(self) -> List[Position]:
        rows = self.conn.execute(
            "SELECT * FROM positions WHERE status = 'open' ORDER BY entry_date, position_id"
        ).fetchall()
        result: List[Position] = []
        for row in rows:
            keys = set(row.keys())
            result.append(Position(
                position_id=row["position_id"],
                strategy_id=row["strategy_id"] if "strategy_id" in keys else "swing-legacy",
                sleeve_id=row["sleeve_id"] if "sleeve_id" in keys else "swing-legacy",
                ts_code=row["ts_code"],
                qty=int(row["quantity"] or 0),
                entry_price=float(row["entry_price"] or 0),
                entry_date=str(row["entry_date"] or ""),
                stop_price=float(row["stop_price"]) if row["stop_price"] is not None else None,
                highest_price=float(row["highest_price"]) if row["highest_price"] is not None else None,
                status=PositionStatus.OPEN,
            ))
        return result

    def equity(self) -> float:
        row = self.conn.execute(
            "SELECT equity FROM equity_snapshots ORDER BY snapshot_date DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return float(row["equity"])
        if self.initial_equity is not None:
            return float(self.initial_equity)
        raise DataUnavailable("position", "no equity snapshot and no initial_equity")

    def cash(self) -> float:
        base = float(self.initial_equity if self.initial_equity is not None else Config.ACCOUNT_EQUITY)
        row = self.conn.execute(
            """
            SELECT COALESCE(SUM(
                CASE WHEN side = 'sell' THEN (fill_price * fill_qty - fees - slippage)
                     ELSE -(fill_price * fill_qty + fees + slippage)
                END
            ), 0) AS net_cashflow
              FROM fills
             WHERE strategy_id != 'swing-legacy'
            """
        ).fetchone()
        if row is not None and row["net_cashflow"] is not None:
            return round(base + float(row["net_cashflow"]), 2)
        snap = self.conn.execute(
            "SELECT cash FROM equity_snapshots WHERE cash IS NOT NULL ORDER BY snapshot_date DESC LIMIT 1"
        ).fetchone()
        if snap is not None and snap["cash"] is not None:
            return float(snap["cash"])
        return base

    def update_open_position(
        self,
        position_id: str,
        close_price: float,
        hold_days_trading: int,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            UPDATE positions
               SET highest_price = MAX(COALESCE(highest_price, entry_price), ?),
                   hold_days_trading = ?,
                   updated_at = ?
             WHERE position_id = ? AND status = 'open'
            """,
            (float(close_price), int(hold_days_trading), now, position_id),
        )
        self.conn.commit()

    def record_decision(
        self,
        decision_id: str,
        trade_date: str,
        ts_code: str,
        strategy_id: str,
        sleeve_id: str,
        action: str,
        data_as_of: str,
        outputs: Dict[str, Any],
        inputs: Optional[Dict[str, Any]] = None,
        rule_version: str = "platform",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT OR REPLACE INTO decisions(
                decision_id, trade_date, ts_code, strategy_id, sleeve_id,
                action, rule_version, data_as_of, inputs_json, outputs_json,
                llm_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                decision_id,
                str(trade_date),
                str(ts_code),
                str(strategy_id),
                str(sleeve_id),
                str(action),
                str(rule_version),
                str(data_as_of),
                json.dumps(inputs or {}, ensure_ascii=False, default=str),
                json.dumps(outputs or {}, ensure_ascii=False, default=str),
                now,
            ),
        )
        self.conn.commit()

    def record_equity_snapshot(
        self,
        snapshot_date: str,
        equity: float,
        cash: float,
        gross_exposure: float,
        realized_pnl: float,
        unrealized_pnl: float,
        benchmark_close: Optional[float] = None,
        strategy_id: str = "",
        sleeve_id: str = "",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT OR REPLACE INTO equity_snapshots(
                snapshot_date, strategy_id, sleeve_id, equity, cash,
                gross_exposure, net_exposure, realized_pnl, unrealized_pnl,
                benchmark_close, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(snapshot_date),
                str(strategy_id),
                str(sleeve_id),
                round(float(equity), 2),
                round(float(cash), 2),
                round(float(gross_exposure), 2),
                round(float(gross_exposure), 2),
                round(float(realized_pnl), 2),
                round(float(unrealized_pnl), 2),
                float(benchmark_close) if benchmark_close is not None else None,
                now,
            ),
        )
        self.conn.commit()

    def realized_pnl(self, include_legacy: bool = False) -> float:
        where = "status = 'closed'"
        if not include_legacy:
            where += " AND strategy_id != 'swing-legacy'"
        rows = self.conn.execute(
            f"SELECT entry_price, exit_price, quantity FROM positions WHERE {where}"
        ).fetchall()
        total = 0.0
        for row in rows:
            entry = float(row["entry_price"] or 0)
            exit_px = float(row["exit_price"] or 0)
            qty = int(row["quantity"] or 0)
            if entry > 0 and exit_px > 0 and qty > 0:
                total += (exit_px - entry) * qty
        fee_where = "" if include_legacy else "WHERE strategy_id != 'swing-legacy'"
        fee_row = self.conn.execute(
            f"SELECT COALESCE(SUM(fees + slippage), 0) AS total_cost FROM fills {fee_where}"
        ).fetchone()
        cost = float(fee_row["total_cost"] or 0) if fee_row else 0.0
        return round(total - cost, 2)

    def closed_positions(self, limit: int = 50, include_legacy: bool = True) -> List[Dict[str, Any]]:
        where = "status = 'closed'"
        if not include_legacy:
            where += " AND strategy_id != 'swing-legacy'"
        rows = self.conn.execute(
            f"""
            SELECT position_id, ts_code, strategy_id, sleeve_id,
                   entry_date, exit_date, entry_price, exit_price,
                   quantity, hold_days_trading, rule_version
              FROM positions
             WHERE {where}
             ORDER BY exit_date DESC, position_id DESC
             LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            entry = float(row["entry_price"] or 0)
            exit_px = float(row["exit_price"] or 0)
            pnl_pct = round((exit_px - entry) / entry * 100.0, 2) if entry > 0 and exit_px > 0 else 0.0
            out.append({
                "position_id": row["position_id"],
                "ts_code": row["ts_code"],
                "strategy_id": row["strategy_id"],
                "sleeve_id": row["sleeve_id"],
                "entry_date": row["entry_date"],
                "exit_date": row["exit_date"],
                "entry_price": entry,
                "exit_price": exit_px,
                "quantity": int(row["quantity"] or 0),
                "hold_days_trading": int(row["hold_days_trading"] or 0),
                "pnl_pct": pnl_pct,
                "rule_version": row["rule_version"] or "",
            })
        return out
