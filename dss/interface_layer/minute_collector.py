"""按自然分钟批量采集沪深主板和主要指数，整批发布到 SQLite。"""

import sys
import os
import re
import json
import time
import argparse
import tushare as ts
import sqlite3
from contextlib import closing
from math import isfinite
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Any, Optional

# 修复 Windows 控制台编码
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# 添加项目根目录到路径
_project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from dss.config import Config
from dss.data_layer.tushare_client import TushareClient
from dss.data_layer.hot_stock_provider import HotStock
from dss.data_layer.minute_data_repo import MinuteDataRepository
from dss.data_layer.minute_feed import collect_minute, universe, INDICES

_TIME_RE = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")


def build_minute_record(
    row: Any,
    ts_code: str,
    trade_date: str,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """用行情自带时间构造分钟记录。

    ``timestamp`` 取“交易日 + 行情 time”，不再用系统写入时间冒充行情时间；
    行情 time 缺失/非法时回退系统时间，并把 ``time_source`` 标为 system。
    """
    now = now or datetime.now()
    raw_time = str(row.get("time", "") or "").strip()
    if _TIME_RE.match(raw_time):
        parts = raw_time.split(":")
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) > 2 else 0
        if 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59:
            time_str = f"{hour:02d}:{minute:02d}:{second:02d}"
            time_source = "quote"
        else:
            time_str = now.strftime("%H:%M:%S")
            time_source = "system"
    else:
        time_str = now.strftime("%H:%M:%S")
        time_source = "system"

    price = float(row.get("price") or 0)
    prev = float(row.get("pre_close") or 0)
    date_str = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}"
    return {
        "timestamp": f"{date_str} {time_str}",
        "price": price,
        "open": float(row.get("open", 0) or 0),
        "pre_close": prev,
        "high": float(row.get("high", 0) or 0),
        "low": float(row.get("low", 0) or 0),
        "volume": int(float(row.get("volume", 0) or 0)),
        "amount": float(row.get("amount", 0) or 0),
        "changepercent": round((price / prev - 1) * 100, 4) if prev > 0 else 0.0,
        "time": time_str,
        "quote_date": trade_date,
        "time_source": time_source,
    }


def load_required_symbols(
    pool_file: Path,
    daily_dir: Path,
    trade_date: Optional[str] = None,
) -> List[Dict[str, str]]:
    """加载当前持仓 + 当日候选，强制加入采集池。"""
    trade_date = trade_date or datetime.now().strftime("%Y%m%d")
    symbols: Dict[str, Dict[str, str]] = {}

    pool_path = Path(pool_file)
    if pool_path.exists():
        try:
            data = json.loads(pool_path.read_text(encoding="utf-8"))
            for entry in data.get("pool", []):
                code = entry.get("ts_code")
                if code:
                    symbols[code] = {"ts_code": code, "name": entry.get("name") or code}
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ 读取持仓池失败: {exc}")

    daily_path = Path(daily_dir) / f"{trade_date}_swing.json"
    if daily_path.exists():
        try:
            data = json.loads(daily_path.read_text(encoding="utf-8"))
            for pick in data.get("new_picks", []):
                code = pick.get("ts_code")
                if code:
                    symbols[code] = {"ts_code": code, "name": pick.get("name") or code}
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ 读取当日候选失败: {exc}")

    return list(symbols.values())


def platform_symbols(db_path, day, last_row=0):
    """读取交易日持仓和已提交的盘中决策。只取新快照，避免每分钟解析全市场。"""
    symbols = {}
    records = []
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        for code, name in conn.execute("""
            SELECT ts_code,name FROM positions WHERE legacy=0 AND strategy_id!='swing-legacy'
            AND entry_date<=? AND (status='open' OR exit_date>=?)
        """, (day, day)):
            symbols[code] = name or code
        for code, in conn.execute("SELECT ts_code FROM session_signals WHERE trade_date=?", (day,)):
            symbols.setdefault(code, code)
        for rid, raw in conn.execute("""
            SELECT rowid,payload_json FROM data_snapshots
            WHERE trade_date=? AND is_intraday=1 AND rowid>? ORDER BY rowid
        """, (day, last_row)):
            last_row = rid
            audit = json.loads(raw)
            if audit.get("run_kind") != "intraday" or audit.get("blocked_by_data"):
                continue
            codes = {item["ts_code"] for key in ("signals", "buys", "sells", "open_positions")
                     for item in audit.get(key, [])}
            for code in sorted(codes):
                f = audit.get("features", {}).get(code, {})
                symbols[code] = f.get("name") or code
                if not f.get("quote_time") or not f.get("close") or not f.get("vol"):
                    continue
                row = dict(f, time=f["quote_time"], price=f["close"], volume=round(f["vol"] * 100))
                record = build_minute_record(row, code, day)
                if record["time_source"] == "quote":
                    records.append((code, record))
    return [{"ts_code": c, "name": n} for c, n in symbols.items()], records, last_row


class MinuteCollector:
    def __init__(self, config: Config):
        self.config = config
        self.client = TushareClient(config)
        self.pro = ts.pro_api(config.TUSHARE_TOKEN, timeout=6)
        self.minute_repo = MinuteDataRepository(config.MINUTE_DATA_DIR)
        self.stock_list = []
        self.last_snapshot = 0
        self.source = "manual"
        self.total_updates = self.successful_updates = 0

    def refresh_stock_list(self, day):
        codes, self.source = universe(self.config, day)
        self.stock_list = [HotStock(code, code) for code in codes]
        print(f"主板 {len(codes)} 只，指数 {len(INDICES)} 个，来源 {self.source}")
        return bool(codes)

    def _sync_platform(self, day):
        try:
            required, records, cursor = platform_symbols(self.config.DB_PATH, day, self.last_snapshot)
            known = {s.ts_code for s in self.stock_list} | set(INDICES)
            for item in required:
                if self.source == "manual" and item["ts_code"] not in known:
                    self.stock_list.append(HotStock(**item))
                    print(f"追加持仓或信号 {item['ts_code']}")
            for code, record in records:
                if self.minute_repo.append_snapshot(day, code, record):
                    print(f"已补录决策报价 {code} {record['time']}")
            self.last_snapshot = cursor
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
            print(f"❌ 同步平台持仓和决策报价失败: {exc}")

    def _update_and_save(self):
        now = datetime.now()
        day, slot = now.strftime("%Y%m%d"), now.strftime("%H:%M")
        if not self.stock_list:
            return False
        result = collect_minute(self.minute_repo.store, self.client, self.pro,
                                [s.ts_code for s in self.stock_list], day, slot, self.source)
        self.total_updates += 1
        if result["saved"]:
            self.successful_updates += result["states"].get("ok", 0)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if slot >= "14:30":
            self._sync_platform(day)
        return result["saved"] and result["states"].get("ok", 0) > 0

    def run_for_minutes(self, minutes=120, *, until=None):
        day = datetime.now().strftime("%Y%m%d")
        if not self.refresh_stock_list(day):
            print("非交易日，跳过采集")
            return
        end = until or datetime.now() + timedelta(minutes=minutes)
        try:
            while datetime.now() < end:
                now = datetime.now()
                # 在分钟开始后数秒采样，避免整点读到上一分钟尚未更新的报价。
                target = now.replace(second=8, microsecond=0)
                if target > now:
                    time.sleep((target-now).total_seconds())
                if datetime.now() >= end:
                    break
                print(f"[{datetime.now():%H:%M:%S}] 第 {self.total_updates + 1} 次更新...", flush=True)
                try:
                    if not self._update_and_save():
                        print("⚠️ 本轮更新失败或已写入")
                except Exception:
                    traceback.print_exc()
                    print("⚠️ 本轮更新失败")
                next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
                wait = (min(next_minute, end) - datetime.now()).total_seconds()
                if wait > 0:
                    time.sleep(wait)
        finally:
            print(f"数据采集结束\n总更新次数: {self.total_updates}\n成功数据点: {self.successful_updates}")

    def run_for_session(self, session):
        now = datetime.now()
        start, stop = ((9, 30), (11, 31)) if session == "morning" else ((13, 0), (15, 1))
        begin = now.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
        end = now.replace(hour=stop[0], minute=stop[1], second=0, microsecond=0)
        if now < begin:
            time.sleep((begin-now).total_seconds())
        if datetime.now() < end:
            self.run_for_minutes(until=end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", choices=["morning", "afternoon"])
    parser.add_argument("--minutes", type=int, default=120)
    args = parser.parse_args()
    collector = MinuteCollector(Config)
    print(f"分钟库 {collector.minute_repo.store.path}", flush=True)
    # OpenClaw 与看门狗可能同时启动，在取价前排除重复任务。
    with (Config.MINUTE_DATA_DIR / ".collector.lock").open("a") as lock:
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("已有采集进程")
                return
        if args.session:
            collector.run_for_session(args.session)
        else:
            collector.run_for_minutes(args.minutes)


if __name__ == "__main__":
    main()
