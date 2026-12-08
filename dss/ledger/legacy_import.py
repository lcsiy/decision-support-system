"""把旧 swing_pool.json 迁移到 SQLite 账本。

迁移原则：
- 27 笔原始记录全部保留，重复组用 `duplicate_of` 标记，不删除。
- 从 daily JSON 重建被 execute_sell 吞掉的老仓，标记 `missing_fill=1`。
- 所有 legacy 记录 `legacy=1`，成交数量/费用未知时留空/0，不用假数据填充。
- 使用确定性 ID + INSERT OR IGNORE，迁移可重复执行。
"""

from __future__ import annotations

import glob
import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _stable_id(prefix: str, *parts: object) -> str:
    raw = "|".join(str(p) for p in parts)
    return f"{prefix}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:20]}"


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dedup_groups(history: List[dict]) -> Dict[Tuple[str, str], List[dict]]:
    grouped: Dict[Tuple[str, str], List[dict]] = {}
    for t in history:
        grouped.setdefault((t["ts_code"], t["buy_date"]), []).append(t)
    for rows in grouped.values():
        rows.sort(key=lambda r: r["sell_date"])
    return grouped


def reconstruct_missing_trades(daily_dir: Path, history: List[dict]) -> List[dict]:
    """从 daily JSON 重建被 execute_sell 吞掉的老仓。"""
    known = {(t["ts_code"], t["buy_date"]) for t in history}
    picks: List[dict] = []
    sells: List[dict] = []

    for path in sorted(glob.glob(str(Path(daily_dir) / "*_swing.json"))):
        d = load_json(Path(path))
        date = d.get("date")
        for p in d.get("new_picks", []):
            picks.append({"date": date, "ts_code": p.get("ts_code"), "entry_price": p.get("entry_price")})
        for s in d.get("pool_review", {}).get("sell_decisions", []):
            sells.append({
                "date": date,
                "ts_code": s.get("ts_code"),
                "exit_price": s.get("exit_price"),
                "pnl_pct": s.get("pnl_pct"),
                "hold_days": s.get("hold_days"),
            })

    used = set()
    missing: List[dict] = []
    for sell in sorted(sells, key=lambda s: s["date"]):
        candidates = [
            p for p in picks
            if p["ts_code"] == sell["ts_code"] and p["date"] < sell["date"]
            and (p["ts_code"], p["date"]) not in used
        ]
        if not candidates:
            continue
        pick = sorted(candidates, key=lambda p: p["date"])[0]
        used.add((pick["ts_code"], pick["date"]))
        if (pick["ts_code"], pick["date"]) in known:
            continue
        if sell["pnl_pct"] is None or pick["entry_price"] is None:
            continue
        missing.append({
            "ts_code": pick["ts_code"],
            "buy_date": pick["date"],
            "buy_price": pick["entry_price"],
            "sell_date": sell["date"],
            "sell_price": sell["exit_price"],
            "sell_reason": "RECONSTRUCTED",
            "sell_confidence": None,
            "hold_days": sell.get("hold_days"),
            "pnl_pct": sell["pnl_pct"],
            "buy_composite_score": 0.0,
            "buy_factors": {},
            "highest_reached": pick["entry_price"],
            "legacy_reconstructed": True,
        })
    return missing


def _insert_legacy_position(
    conn: sqlite3.Connection,
    trade: dict,
    *,
    duplicate_of: Optional[str] = None,
    missing_fill: bool = False,
) -> str:
    ts_code = trade["ts_code"]
    buy_date = trade["buy_date"]
    sell_date = trade["sell_date"]
    buy_price = float(trade["buy_price"])
    sell_price = float(trade["sell_price"]) if trade.get("sell_price") is not None else None
    position_id = _stable_id("legacy", ts_code, buy_date, sell_date, trade.get("pnl_pct"))
    now = _now()
    source = "legacy_reconstructed" if missing_fill else "legacy"
    notes = "reconstructed from daily JSON; quantity/fees unknown" if missing_fill else "legacy trade_history; quantity/fees unknown"

    conn.execute(
        """
        INSERT OR IGNORE INTO positions(
            position_id, ts_code, name, status, entry_date, exit_date,
            entry_price, exit_price, quantity, stop_price, target_price,
            highest_price, hold_days_trading, strategy_version, rule_version,
            legacy, duplicate_of, missing_fill, notes, created_at, updated_at
        ) VALUES (?, ?, ?, 'closed', ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, 'legacy', 'legacy',
                  1, ?, ?, ?, ?, ?)
        """,
        (
            position_id, ts_code, trade.get("name") or ts_code, buy_date, sell_date,
            buy_price, sell_price, trade.get("highest_reached"), int(trade.get("hold_days") or 0),
            duplicate_of, 1 if missing_fill else 0, notes, now, now,
        ),
    )

    for side, price, date, reason in (
        ("buy", buy_price, buy_date, "LEGACY"),
        ("sell", sell_price, sell_date, trade.get("sell_reason", "LEGACY")),
    ):
        if price is None:
            continue
        order_id = _stable_id(f"{position_id}-{side}")
        fill_id = _stable_id(f"{order_id}-fill")
        conn.execute(
            """
            INSERT OR IGNORE INTO orders(
                order_id, position_id, ts_code, side, status, decision_price,
                order_price, order_qty, order_time, reason, rule_version,
                data_as_of, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'filled', ?, ?, NULL, ?, ?, 'legacy', ?, ?, ?)
            """,
            (order_id, position_id, ts_code, side, price, price, date, reason, date, now, now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO fills(
                fill_id, order_id, position_id, ts_code, side, fill_price,
                fill_qty, fees, slippage, fill_time, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, 0, 0, ?, ?, ?)
            """,
            (fill_id, order_id, position_id, ts_code, side, price, date, source, now),
        )
    return position_id


def import_legacy_trades(
    conn: sqlite3.Connection,
    history: List[dict],
    reconstructed: Optional[List[dict]] = None,
) -> dict:
    """导入 legacy 交易，返回统计。可重复执行（幂等）。"""
    grouped = dedup_groups(history)
    duplicate_count = 0
    inserted = 0

    for (ts_code, buy_date), rows in grouped.items():
        kept = rows[-1]
        kept_id = _stable_id("legacy", ts_code, buy_date, kept["sell_date"], kept.get("pnl_pct"))
        for row in rows:
            duplicate_of = None
            if row is not kept:
                duplicate_of = kept_id
                duplicate_count += 1
            pid = _insert_legacy_position(conn, row, duplicate_of=duplicate_of)
            inserted += 1

    for trade in reconstructed or []:
        _insert_legacy_position(conn, trade, missing_fill=True)
        inserted += 1

    conn.commit()
    return {
        "raw_count": len(history),
        "reconstructed_count": len(reconstructed or []),
        "duplicate_count": duplicate_count,
        "inserted_or_existing": inserted,
        "validate": validate_import(conn),
    }


def validate_import(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) AS n FROM positions WHERE legacy=1").fetchone()["n"]
    duplicates = conn.execute(
        "SELECT COUNT(*) AS n FROM positions WHERE legacy=1 AND duplicate_of IS NOT NULL"
    ).fetchone()["n"]
    missing_fill = conn.execute(
        "SELECT COUNT(*) AS n FROM positions WHERE legacy=1 AND missing_fill=1"
    ).fetchone()["n"]
    effective = total - duplicates
    rows = conn.execute(
        "SELECT entry_price, exit_price FROM positions "
        "WHERE legacy=1 AND duplicate_of IS NULL AND entry_price > 0 AND exit_price IS NOT NULL"
    ).fetchall()
    pnls = [(r["exit_price"] - r["entry_price"]) / r["entry_price"] * 100 for r in rows]
    return {
        "legacy_positions": total,
        "duplicates": duplicates,
        "effective_positions": effective,
        "missing_fill": missing_fill,
        "avg_pnl_pct": round(sum(pnls) / len(pnls), 3) if pnls else None,
        "sum_pnl_pct": round(sum(pnls), 2) if pnls else None,
    }


def import_from_file(
    conn: sqlite3.Connection,
    pool_path: Path,
    daily_dir: Optional[Path] = None,
) -> dict:
    pool = load_json(Path(pool_path))
    history = pool.get("trade_history", [])
    reconstructed = reconstruct_missing_trades(Path(daily_dir), history) if daily_dir else []
    return import_legacy_trades(conn, history, reconstructed)
