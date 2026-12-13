"""分时快照仓。一次轮询一次事务，报价时间与整批可用时间分开记录。"""
from __future__ import annotations

import json
import os
from tempfile import TemporaryDirectory
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS minute_batches(
    day TEXT, slot TEXT, available_at TEXT NOT NULL, universe_source TEXT NOT NULL,
    expected INTEGER, received INTEGER, valid INTEGER, fresh INTEGER, requests INTEGER,
    fetch_seconds REAL, problems TEXT,
    PRIMARY KEY(day,slot)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS minute_runtime(
    day TEXT, slot TEXT, total_seconds REAL, requests INTEGER, bar_error TEXT,
    PRIMARY KEY(day,slot)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS minute_bar_batches(
    day TEXT, slot TEXT, expected INTEGER, current_count INTEGER, missing INTEGER,
    missing_sample TEXT, requests INTEGER, written INTEGER, error TEXT,
    PRIMARY KEY(day,slot)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS minute_quotes(
    day TEXT, slot TEXT, code TEXT, seq INTEGER, kind TEXT, source TEXT,
    timestamp TEXT, time TEXT, state TEXT, price REAL, open REAL, pre_close REAL,
    high REAL, low REAL, volume INTEGER, amount REAL, changepercent REAL,
    bid REAL, ask REAL, quote_date TEXT, time_source TEXT,
    PRIMARY KEY(day,slot,code,seq)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS minute_by_symbol ON minute_quotes(code,day,slot);
CREATE TABLE IF NOT EXISTS stock_bars(
    day TEXT, slot TEXT, code TEXT, open REAL, high REAL, low REAL, close REAL,
    volume REAL, amount REAL, available_at TEXT NOT NULL,
    PRIMARY KEY(day,slot,code)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS bar_by_symbol ON stock_bars(code,day,slot);
CREATE TABLE IF NOT EXISTS minute_imports(
    filename TEXT PRIMARY KEY, sha256 TEXT NOT NULL, n INTEGER NOT NULL
);
"""
INSERT = "INSERT INTO minute_quotes VALUES (" + ",".join(["?"] * 21) + ")"


def quote_tuple(day, slot, code, record, *, seq=0, kind="stock", source="live", state="ok"):
    keys = ("timestamp", "time", "price", "open", "pre_close", "high", "low", "volume",
            "amount", "changepercent", "bid", "ask", "quote_date", "time_source")
    values = [record.get(k) for k in keys]
    return day, slot, code, seq, kind, source, *values[:2], state, *values[2:]


def _cutoff(as_of):
    if as_of.tzinfo is not None:
        from zoneinfo import ZoneInfo
        as_of = as_of.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    return as_of.isoformat(timespec="microseconds"), as_of.strftime("%Y%m%d%H:%M")


class MinuteStore:
    def __init__(self, directory):
        self.path = Path(directory) / "minutes.db"

    @contextmanager
    def connect(self, *, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
            with db:
                yield db

    def publish(self, day, slot, rows, source, requests, elapsed, problems):
        if not rows or len({r[2] for r in rows}) != len(rows) or any(r[:2] != (day, slot) for r in rows):
            raise ValueError("分时批次代码重复、日期不符或为空")
        states = [r[8] for r in rows]
        received = len(states) - states.count("missing")
        fresh = states.count("ok")
        valid = fresh + states.count("stale")
        with self.connect(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM minute_batches WHERE day=? AND slot=?", (day, slot)).fetchone():
                db.execute("UPDATE minute_batches SET available_at=? WHERE day=? AND slot=? AND available_at='~pending'",
                           (datetime.now().isoformat(timespec="microseconds"), day, slot))
                return False
            db.executemany(INSERT, rows)
            db.execute("INSERT INTO minute_batches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (day, slot, "~pending", source, len(rows), received, valid, fresh,
                        requests, elapsed, json.dumps(problems)))
            db.commit()
            # 数据事务完成后才能记录可用时间。未确认标记排序晚于任何 ISO 时点。
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE minute_batches SET available_at=? WHERE day=? AND slot=? AND available_at='~pending'",
                       (datetime.now().isoformat(timespec="microseconds"), day, slot))
        return True

    def series(self, day, code, *, as_of=None, end=None):
        """研究时可指定截止时间，旧 CSV 无可靠可用时间，不参与严格时点计算。"""
        query = """SELECT q.* FROM minute_quotes q LEFT JOIN minute_batches b USING(day,slot)
                   WHERE q.day=? AND q.code=? AND q.state='ok'"""
        params = [day, code]
        if as_of is not None:
            stamp, minute = _cutoff(as_of)
            query += """ AND b.available_at<=? AND q.source='live'
                         AND q.timestamp<=? AND q.day||q.slot<=?"""
            params.extend((stamp, stamp.replace("T", " "), minute))
        if end:
            query += " AND q.slot<=?"
            params.append(end)
        with self.connect() as db:
            frame = pd.read_sql_query(query + " ORDER BY q.slot,q.seq", db, params=params)
        if not frame.empty:
            frame["timestamp"] = pd.to_datetime(frame.timestamp)
        return frame

    def cross_section(self, day, slot, *, as_of, min_coverage=1.0):
        """返回指定分钟已发布的新鲜报价，缺批或未达到显式覆盖阈值时拒绝计算。"""
        if not 0 < min_coverage <= 1:
            raise ValueError("覆盖率阈值应在 (0,1]")
        stamp, minute = _cutoff(as_of)
        with self.connect() as db:
            batch = db.execute("""SELECT * FROM minute_batches
                WHERE day=? AND slot=? AND available_at<=?""",
                (day, slot, stamp)).fetchone()
            if day + slot > minute or not batch or batch["fresh"] < min_coverage * batch["expected"]:
                raise ValueError("该时点尚无满足覆盖率的完整批次")
            frame = pd.read_sql_query("""SELECT * FROM minute_quotes WHERE day=? AND slot=?
                AND source='live' AND state='ok' AND timestamp<=? ORDER BY code""",
                db, params=(day, slot, stamp.replace("T", " ")))
            if len(frame) < min_coverage * batch["expected"]:
                raise ValueError("可见报价不足")
            frame.attrs["batch"] = dict(batch)
            return frame

    def publish_bars(self, rows):
        """只记录首次可见版本，重启和重复返回不会覆盖当时的价格。"""
        if not rows:
            return 0
        with self.connect(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            token = "~pending"
            batch = list(rows)
            db.executemany("INSERT OR IGNORE INTO stock_bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                           ((*row, token) for row in batch))
            written = db.total_changes
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            stamp = datetime.now().isoformat(timespec="microseconds")
            for day, slot in {(r[0], r[1]) for r in batch}:
                db.execute("UPDATE stock_bars SET available_at=? WHERE day=? AND slot=? AND available_at LIKE '~%'",
                           (stamp, day, slot))
            return written

    def bars(self, day, *, as_of, code=None, slot=None):
        """标准一分钟 K 线。按股票取当日序列，或按结束分钟取市场截面。"""
        if not code and not slot:
            raise ValueError("至少指定股票或分钟")
        query = "SELECT * FROM stock_bars WHERE day=? AND available_at<=? AND day||slot<=?"
        params = [day, *_cutoff(as_of)]
        if code:
            query += " AND code=?"
            params.append(code)
        if slot:
            query += " AND slot=?"
            params.append(slot)
        with self.connect() as db:
            return pd.read_sql_query(query+" ORDER BY slot,code", db, params=params)

    def backup(self, destination):
        """在线备份包含已提交的 WAL 数据，生成可迁移单文件。"""
        path = Path(destination)
        with TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / "backup.db"
            with self.connect() as src, closing(sqlite3.connect(staged)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("分钟库备份校验失败")
            os.link(staged, path)  # 仅在目标不存在时原子发布


def session_health(store, day, session):
    """核对计划中的每个采样时点，不把整批缺失或部分返回当作成功。"""
    start = {"morning": 9 * 60 + 30, "afternoon": 13 * 60}[session]
    slots = [f"{m//60:02}:{m%60:02}" for m in range(start, start + 121)]
    batches = []
    bars = {}
    runtime = {}
    bad_index = set()
    if store.path.exists():
        with store.connect() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='stock_bars'").fetchone():
                bars = dict(db.execute("""SELECT slot,count(*) FROM stock_bars WHERE day=? AND available_at NOT LIKE '~%'
                    AND slot BETWEEN ? AND ? GROUP BY slot""", (day, slots[1], slots[-1])))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='minute_runtime'").fetchone():
                runtime = {r["slot"]: r for r in db.execute(
                    "SELECT * FROM minute_runtime WHERE day=? AND slot BETWEEN ? AND ?",
                    (day, slots[0], slots[-1]))}
            bad_index = {r[0] for r in db.execute("""SELECT DISTINCT slot FROM minute_quotes
                WHERE day=? AND slot BETWEEN ? AND ? AND kind='index' AND state!='ok'""",
                (day, slots[0], slots[-1]))}
            batches = db.execute("""SELECT * FROM minute_batches
                WHERE day=? AND slot BETWEEN ? AND ? ORDER BY slot""", (day, slots[0], slots[-1])).fetchall()
    got = {r["slot"] for r in batches}
    missing = [s for s in slots if s not in got]
    def duration(row):
        stats = runtime.get(row["slot"])
        return stats["total_seconds"] if stats else row["fetch_seconds"]

    incomplete = [r["slot"] for r in batches if r["available_at"].startswith("~") or r["expected"] != r["received"]
                  or r["universe_source"] == "warehouse" or duration(r) >= 60 or r["slot"] in bad_index
                  or (r["slot"] in runtime and runtime[r["slot"]]["bar_error"])
                  or r["fresh"] < .98 * r["expected"]
                  or set(json.loads(r["problems"])) - {"no_price", "no_volume", "stale"}]
    from dss.data_layer.minute_feed import INDICES
    thin_bars = [r["slot"] for r in batches if r["slot"] != slots[0] and
                 bars.get(r["slot"], 0) < r["expected"] - len(INDICES)]
    return dict(bar_slots=len(bars), thin_bars=thin_bars, bar_rows=sum(bars.values()), batches=len(got), planned=len(slots), missing=missing, incomplete=incomplete,
                peak_seconds=max((duration(r) for r in batches), default=0),
                expected=sum(r["expected"] for r in batches), received=sum(r["received"] for r in batches),
                fresh=sum(r["fresh"] for r in batches))
