"""沪深主板与指数分批取价。相同数字代码的指数和股票在不同请求中解析。"""
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from math import isfinite
from pathlib import Path

from dss.data_layer.minute_store import quote_tuple
from dss.strategies.common import is_main_board

INDICES = {
    "000001.SH": "上证指数", "399001.SZ": "深证成指", "000016.SH": "上证50",
    "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000",
    "399006.SZ": "创业板指",
}
BATCH_SIZE = 500


def universe(config, day, *, probe=False):
    """每场只刷新一次日历和上市清单。失败时使用本地仓，并标明降级。"""
    import tushare as ts

    pro = ts.pro_api(config.TUSHARE_TOKEN, timeout=8)
    warehouse = (Path(config.DATA_DIR) / "warehouse/market.db").resolve().as_uri() + "?mode=ro"
    if not probe:
        try:
            cal = pro.trade_cal(exchange="SSE", start_date=day, end_date=day)
            opened = int(cal.loc[cal.cal_date.astype(str) == day, "is_open"].iloc[0])
        except Exception as exc:
            with closing(sqlite3.connect(warehouse, uri=True)) as db:
                row = db.execute("SELECT is_open FROM trade_cal WHERE cal_date=?", (day,)).fetchone()
            if not row:
                raise RuntimeError("无法确认当日交易日历") from exc
            opened = int(row[0])
        if not opened:
            return [], "closed"
    try:
        with closing(sqlite3.connect(warehouse, uri=True)) as db:
            local = {c for c, in db.execute("""
                SELECT ts_code FROM stock_basic
                WHERE list_date<=? AND (COALESCE(delist_date,'')='' OR delist_date>?)
            """, (day, day)) if is_main_board(c)}
    except sqlite3.Error:
        local = set()
    try:
        df = pro.stock_basic(list_status="L", fields="ts_code,market,list_date")
        codes = {c for c in df.loc[(df.market == "主板") & (df.list_date.astype(str) <= day), "ts_code"]
                 if c.endswith((".SH", ".SZ"))}
        if not codes or len(codes) < .98 * len(local):
            raise ValueError("主板清单覆盖异常")
        return sorted(codes), "stock_basic"
    except Exception as exc:
        if not local:
            raise RuntimeError("无可用的主板清单") from exc
        print(f"⚠️ 上市清单刷新失败，使用本地仓 ({type(exc).__name__})", flush=True)
        return sorted(local), "warehouse"


def normalize(row, day, sampled, *, probe=False):
    if row is None:
        return {}, "missing"
    date = str(row.get("date", "")).replace("-", "")
    clock = str(row.get("time", ""))
    data = dict(quote_date=date, time=clock, time_source="quote")
    try:
        tick = datetime.strptime(date + " " + clock, "%Y%m%d %H:%M:%S")
        data["timestamp"] = tick.isoformat(sep=" ")
        if date != day:
            return data, "wrong_date"
        for key in ("price", "pre_close", "open", "high", "low", "volume", "amount", "bid", "ask"):
            v = row.get(key)
            if key in ("bid", "ask") and not v:
                continue
            data[key] = float(v)
            if not isfinite(data[key]) or data[key] < 0:
                return {}, "invalid"
        if not data["price"]:
            return data, "no_price"
        if not data["volume"]:
            return data, "no_volume"
        if not data["pre_close"] or data["high"] < data["low"]:
            return data, "invalid"
        data["changepercent"] = round((data["price"] / data["pre_close"] - 1) * 100, 4)
        # 非交易时段试验只验证快照日期和格式，不声称盘中新鲜度。
        if not probe and not -5 <= (sampled - tick).total_seconds() <= 60:
            return data, "stale"
        return data, "ok"
    except (ValueError, TypeError, OverflowError):
        return data, "invalid"


def collect(store, client, codes, day, slot, source, *, probe=False, clock=None, delayed=None):
    clock = clock or datetime.now
    started = time.monotonic()
    instruments = [(c, "stock") for c in codes] + [(c, "index") for c in INDICES]
    pending = instruments
    by_code = {}
    calls = 0
    deadline = started + 45
    for attempt in range(2):
        retry = []
        for kind in ("stock", "index"):
            group = [c for c, k in pending if k == kind]
            for i in range(0, len(group), BATCH_SIZE):
                batch = group[i:i+BATCH_SIZE]
                if time.monotonic() >= deadline:
                    break
                # Tushare 返回的 code 没有交易所前缀。
                symbols = [c[-2:].lower() + c[:6] for c in batch]
                calls += 1
                try:
                    df = client.get_realtime_quotes(symbols)
                    raw = {} if df is None else {str(r["code"]).zfill(6): r for r in df.to_dict("records")}
                except Exception as exc:
                    print(f"⚠️ 行情批次失败 {kind} {i} {type(exc).__name__}")
                    raw = {}
                sampled = clock()
                for code in batch:
                    data, state = normalize(raw.get(code[:6]), day, sampled, probe=probe)
                    if delayed is not None and not attempt and kind == "index" and state == "stale":
                        delayed.append(code)
                    elif state in ("invalid", "missing", "wrong_date") or (kind == "index" and state == "stale"):
                        retry.append((code, kind))
                        if code in by_code and state == "missing":
                            continue
                    by_code[code] = quote_tuple(day, slot, code, data, kind=kind, state=state)
        if not retry or attempt or time.monotonic() >= deadline:
            break
        pending = retry
        time.sleep(.25)
    rows = [by_code[c] if c in by_code else quote_tuple(day, slot, c, {}, kind=k, state="missing")
            for c, k in instruments]
    counts = Counter(r[8] for r in rows)
    fetched = time.monotonic() - started
    saved = store.publish(day, slot, rows, source, calls, round(fetched, 4),
                          {k: n for k, n in counts.items() if k != "ok"})
    return dict(day=day, slot=slot, expected=len(rows), received=len(rows)-counts["missing"],
                indices=sum(r[8] == "ok" for r in rows if r[4] == "index"),
                states=dict(counts), requests=calls, fetch_seconds=round(fetched, 4),
                total_seconds=round(time.monotonic()-started, 4), saved=saved)


def _retry_indices(store, client, day, slot, delayed, clock, sleep, result):
    """尾盘深市指数可能到 14:58:51 才更新。原始批次已发布，等待期间不持有写锁。"""
    target = datetime.strptime(day + slot + ":53", "%Y%m%d%H:%M:%S")
    now = clock()
    if now.strftime("%Y%m%d%H:%M") != day + slot:
        return 0
    if now < target:
        sleep((target - now).total_seconds())
    now = clock()
    if now.strftime("%Y%m%d%H:%M") != day + slot or now.second > 55:
        return 0
    symbols = [c[-2:].lower() + c[:6] for c in delayed]
    result["requests"] += 1
    frame = client.get_realtime_quotes(symbols)
    raw = {} if frame is None else {str(r["code"]).zfill(6): r for r in frame.to_dict("records")}
    received = clock()
    if received.strftime("%Y%m%d%H:%M") != day + slot:
        return 0
    rows = []
    for code in delayed:
        data, state = normalize(raw.get(code[:6]), day, received)
        if state == "ok" and slot <= data["time"] <= received.strftime("%H:%M:%S"):
            rows.append(quote_tuple(day, slot, code, data, seq=1, kind="index", source="index_retry"))
    return store.publish_indices(day, slot, rows)


def collect_minute(store, client, codes, day, slot, source, *, probe=False, clock=None, sleep=None):
    """先发布快照，14:58 仅对过期指数延迟批量重试一次。"""
    clock = clock or datetime.now
    started = time.monotonic()
    delayed = [] if slot == "14:58" and not probe else None
    result = collect(store, client, codes, day, slot, source, probe=probe, clock=clock, delayed=delayed)
    if result["saved"]:
        if delayed:
            try:
                recovered = _retry_indices(store, client, day, slot, delayed, clock, sleep or time.sleep, result)
            except Exception as exc:
                # 补充查询或写入失败，不撤销已经发布的原批次，也不跳过运行统计。
                result["retry_error"] = type(exc).__name__
                recovered = 0
            result["indices"] += recovered
            result["recovered_indices"] = recovered
            result["states"]["ok"] = result["states"].get("ok", 0) + recovered
            result["states"]["stale"] -= recovered
        result["total_seconds"] = round(time.monotonic()-started, 4)
        try:
            with store.connect(write=True) as db:
                db.execute("INSERT INTO minute_runtime VALUES(?,?,?,?,NULL)",
                           (day, slot, result["total_seconds"], result["requests"]))
        except sqlite3.Error as exc:
            result["runtime_error"] = type(exc).__name__
            print(f"⚠️ 已发布快照 {slot}，运行统计未保存 {type(exc).__name__}")
    return result
