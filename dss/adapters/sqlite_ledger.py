"""SQLite 账本适配器：LedgerPort 的本地实现。

v2 schema 没有 strategy_id/sleeve_id 列时，legacy 记录归入 swing-legacy；
v3 迁移后自动读取真实列。
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, Dict, List, Optional

from dss.config import Config
from dss.performance.metrics import ledger_trades
from dss.risk_management.account_guard import AccountKillSwitch, AccountState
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
        self._in_cycle = False
        self.rule_version = None
        self.strategy_versions = {}

    def bind_version(self, day, run_id, definition):
        self.rule_version = "run:" + run_id
        self.strategy_versions = definition["enabled"]
        self.conn.execute("INSERT OR IGNORE INTO performance_versions VALUES (?,?,?)",
                          (run_id, day, json.dumps(definition, ensure_ascii=False, default=str)))

    def begin_cycle(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "SELECT equity-realized_pnl-unrealized_pnl FROM equity_snapshots ORDER BY snapshot_date LIMIT 1"
            ).fetchone()
            if self.initial_equity is None:
                self.initial_equity = row[0] if row and row[0] is not None else Config.ACCOUNT_EQUITY
            if (not math.isfinite(self.initial_equity) or self.initial_equity <= 0 or
                    (row and row[0] is not None and not math.isclose(
                        row[0], self.initial_equity, abs_tol=.020000001, rel_tol=0))):
                raise ValueError("初始本金与原账本不一致，请核对本金配置与历史净值")
            self._in_cycle = True
        except Exception:
            self.conn.rollback()
            self._in_cycle = False
            raise

    def adjustment_ratios(self, positions, features, day, persist):
        """保留原成交，按持仓期间除权事件记录再投资等价份额。重复会话不会重复入账。"""
        if persist and not self._in_cycle:
            raise RuntimeError("持仓权益调整必须与当日成交处于同一交易事务")
        result = {}
        for pos in positions:
            events = dict(self.conn.execute(
                "SELECT trade_date,ratio FROM position_adjustments WHERE position_id=? AND trade_date<=?",
                (pos.position_id, day)))
            for date, ratio in features.get(pos.ts_code, {}).get("price_links", ()):
                if pos.entry_date < date <= day and date not in events:
                    if not math.isfinite(ratio) or ratio <= 0:
                        raise ValueError("无效的权益衔接因子")
                    events[date] = ratio
                    if persist:
                        self.conn.execute("INSERT INTO position_adjustments VALUES (?,?,?)",
                                          (pos.position_id, date, ratio))
            result[pos.position_id] = math.prod(events.values())
        return result

    def finish_cycle(self):
        self.conn.commit()
        self._in_cycle = False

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
                    stop_price=stop_price, commit=False,
                    target_price=target_price,
                    position_id=trade.position_id,
                    strategy_id=trade.strategy_id,
                    sleeve_id=trade.sleeve_id,
                    strategy_version=self.strategy_versions.get(trade.strategy_id),
                    rule_version=self.rule_version or f"platform:{trade.strategy_id}:{trade.sleeve_id}",
                )
        else:
            close_position(
                self.conn, trade.position_id, trade.trade_date, trade.price,
                hold_days_trading=hold_days_trading, commit=False,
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
            rule_version=self.rule_version or "platform",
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
            client_fill_id=trade.trade_id, commit=not self._in_cycle,
        )

    def positions(self) -> List[Position]:
        rows = self.conn.execute(
            "SELECT * FROM positions WHERE status = 'open' AND legacy=0 AND strategy_id!='swing-legacy' ORDER BY entry_date, position_id"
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
            settled = sum(t["adjustment_pnl"] for t in ledger_trades(self.conn))
            return round(base + float(row["net_cashflow"]) + settled, 2)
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
        if not self._in_cycle:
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
                self.rule_version or str(rule_version),
                str(data_as_of),
                json.dumps(inputs or {}, ensure_ascii=False, default=str),
                json.dumps(outputs or {}, ensure_ascii=False, default=str),
                now,
            ),
        )
        if not self._in_cycle:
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
        if not self._in_cycle:
            self.conn.commit()

    def buy_cost(self, position_id):
        return self.conn.execute(
            "SELECT COALESCE(SUM(fees+slippage),0) FROM fills WHERE side='buy' AND position_id=?",
            (position_id,),
        ).fetchone()[0]

    def realized_pnl(self, include_legacy: bool = False) -> float:
        return round(sum(t['net_pnl'] for t in ledger_trades(self.conn, include_legacy)), 2)

    def closed_positions(self, limit: int = 50, include_legacy: bool = False) -> List[Dict[str, Any]]:
        rows = ledger_trades(self.conn, include_legacy)
        if include_legacy and self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_positions'"
        ).fetchone():
            rows.extend(dict(t, archived=True) for t in ledger_trades(self.conn, True, archived=True))
            rows.sort(key=lambda t: t["exit_date"] or "")
        return rows[::-1][:limit]

    def latest_mark(self, position):
        row = self.conn.execute(
            "SELECT mark FROM daily_marks WHERE position_id=? ORDER BY trade_date DESC LIMIT 1",
            (position.position_id,),
        ).fetchone()
        return row[0] if row else position.entry_price

    def risk_event(self, action, reason, date, equity):
        if not reason.strip():
            raise ValueError("必须填写风控原因")
        self.conn.execute(
            """INSERT INTO risk_events(action,reason,trade_date,sell_rowid,equity,created_at)
               SELECT ?,?,?,COALESCE(MAX(rowid),0),?,? FROM fills WHERE side='sell'""",
            (action, reason, date, equity, datetime.now().isoformat()),
        )
        if not self._in_cycle:
            self.conn.commit()

    def risk_pause(self, date, equity, persist=False, simulated_sells=(), *, sessions=(),
                   automatic=False, ready=False):
        self.risk_multiplier = 1.0
        last = self.conn.execute("SELECT * FROM risk_events ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            elapsed = sum(last["trade_date"] < d <= date for d in sessions)
            if last["action"] == "STOP_NEW":
                return last["reason"]
            if last["action"] == "COOLDOWN":
                if not (automatic and elapsed >= 5 and ready):
                    return last["reason"]
                if persist:
                    self.risk_event("RESUME_HALF", "冷却期结束且允许开仓，五日半风险", date, equity)
                self.risk_multiplier = .5
                return ""
            if last["action"] == "RESUME_HALF" and elapsed < 5:
                self.risk_multiplier = .5
        peak = self.conn.execute(
            "SELECT MAX(equity) FROM equity_snapshots WHERE snapshot_date>?",
            (last['trade_date'] if last else '',),
        ).fetchone()[0]
        peak = max(peak or 0, last['equity'] if last else self.initial_equity or equity)
        losses = 0
        checker = AccountKillSwitch()
        pnls = [t['net_pnl'] for t in ledger_trades(self.conn)
                if not last or t['sell_rowid'] > last['sell_rowid']]
        for pnl in pnls + list(simulated_sells):
            losses = losses + 1 if pnl < 0 else 0
            if losses >= checker.max_consecutive_losses:
                break
        decision = checker.evaluate(AccountState(equity, peak, losses))
        reason = " / ".join(decision.reasons)
        if decision.triggered and persist:
            self.risk_event("COOLDOWN" if automatic else "STOP_NEW", reason, date, equity)
        return reason

    def restore_budgets(self, registry, date, sessions):
        for strategy in registry.enabled():
            budget = getattr(strategy, "budget", None)
            if budget is None:
                continue
            rows = self.conn.execute(
                """SELECT ts_code,MAX(trade_date) FROM session_signals
                WHERE strategy_id=? AND trade_date<=? GROUP BY ts_code""",
                (strategy.metadata.strategy_id, date),
            )
            budget.restore(date, sessions, dict(rows))

    def record_daily_state(self, date, signals, positions, budgets):
        self.conn.executemany(
            "INSERT OR IGNORE INTO session_signals VALUES (?,?,?)",
            [(date, s.strategy_id, s.ts_code) for s in signals],
        )
        totals = dict.fromkeys(budgets, 0.0)
        for t in ledger_trades(self.conn):
            sid = t["strategy_id"]
            totals[sid] = totals.get(sid, 0) + t["net_pnl"]
        for p in positions:
            sid = p["strategy_id"]
            totals[sid] = totals.get(sid, 0) + p["net_pnl"]
            self.conn.execute("INSERT OR REPLACE INTO daily_marks VALUES (?,?,?,?)",
                              (date, p["position_id"], p["mark_price"], int(p["stale"])))
        self.conn.executemany(
            "INSERT OR REPLACE INTO strategy_pnl VALUES (?,?,?,?)",
            [(date, sid, round(pnl, 2), budgets.get(sid, self.initial_equity))
             for sid, pnl in totals.items()],
        )
        if not self._in_cycle:
            self.conn.commit()

    def save_snapshot(self, snapshot, payload):
        self.conn.execute(
            """INSERT INTO data_snapshots
            (as_of,trade_date,source,adjustment,is_intraday,payload_json,created_at)
            VALUES (?,?,?,?,?,?,?)""",
            (datetime.now().isoformat(timespec="microseconds"), snapshot.trade_date,
             snapshot.source, snapshot.adjustment, int(snapshot.is_intraday),
             json.dumps(payload, ensure_ascii=False, default=str), datetime.now().isoformat()),
        )
        if not self._in_cycle:
            self.conn.commit()
