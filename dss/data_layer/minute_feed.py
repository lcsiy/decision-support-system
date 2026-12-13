"""沪深主板与指数分批取价。相同数字代码的指数和股票在不同请求中解析。"""
import json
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


def collect(store, client, codes, day, slot, source, *, probe=False, clock=None):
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
                    if state in ("invalid", "missing", "wrong_date"):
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


def fetch_stock_bars(store, pro, codes, day, slot, *, deadline=None):
    """每批不超过 1000 只。只接收同日、已结束的本分钟或上一分钟，禁止向前填充。"""
    if slot in ("09:30", "13:00"):
        return dict(expected=0, written=0, requests=0)
    started = time.monotonic()
    result = dict(expected=len(codes), written=0, requests=0)
    rows = {}
    for offset in range(0, len(codes), 1000):
        if deadline is not None and time.monotonic() >= deadline:
            result["error"] = "deadline"
            break
        batch = codes[offset:offset+1000]
        result["requests"] += 1
        try:
            frame = pro.rt_min(ts_code=",".join(batch), freq="1MIN")
            _parse_bars(frame, set(batch), day, slot, rows)
        except Exception as exc:
            result["error"] = type(exc).__name__
    current = {code for stamp, code in rows if stamp == slot}
    result.update(current=len(current), missing=len(set(codes)-current),
                  missing_sample=sorted(set(codes)-current)[:20])
    try:
        result["written"] = store.publish_bars(rows.values())
    except Exception as exc:
        result["error"] = type(exc).__name__
    result["seconds"] = round(time.monotonic()-started, 4)
    return result


def _parse_bars(frame, valid, day, slot, rows):
    hh, mm = map(int, slot.split(":"))
    minute = hh * 60 + mm
    for r in frame.itertuples(index=False):
        when = str(r.time)
        try:
            tick = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        stamp = tick.strftime("%H:%M")
        if (r.ts_code not in valid or tick.strftime("%Y%m%d") != day
                or not ("09:30" < stamp <= "11:30" or "13:00" < stamp <= "15:00")
                or tick.second != 0):
            continue
        if not 0 <= minute - (tick.hour * 60 + tick.minute) <= 1:
            continue
        try:
            values = tuple(map(float, (r.open, r.high, r.low, r.close, r.vol, r.amount)))
        except (TypeError, ValueError):
            continue
        o, h, l, c, vol, amount = values
        if (not all(map(isfinite, values)) or min(vol, amount) < 0
                or not 0 < l <= min(o, c) <= max(o, c) <= h):
            continue
        rows[stamp, r.ts_code] = (day, stamp, r.ts_code, *values)


def collect_minute(store, client, pro, codes, day, slot, source, *, probe=False):
    started = time.monotonic()
    # 先确保报价可查询，再请求标准线。故障时仍为下一轮留时间。
    result = collect(store, client, codes, day, slot, source, probe=probe)
    if result["saved"] and time.monotonic()-started < 49:
        result["bars"] = fetch_stock_bars(store, pro, codes, day, slot, deadline=started+52)
    result["total_seconds"] = round(time.monotonic()-started, 4)
    if result["saved"]:
        bars = result.get("bars", {})
        expected = 0 if slot in ("09:30", "13:00") else len(codes)
        missing = bars.get("missing", expected)
        error = bars.get("error") if bars else "deadline"
        with store.connect(write=True) as db:
            db.execute("INSERT INTO minute_bar_batches VALUES(?,?,?,?,?,?,?,?,?)",
                       (day, slot, expected, bars.get("current", 0), missing,
                        json.dumps(bars.get("missing_sample", codes[:20] if missing else [])),
                        bars.get("requests", 0), bars.get("written", 0), error))
            db.execute("INSERT INTO minute_runtime VALUES(?,?,?,?,?)",
                       (day, slot, result["total_seconds"], result["requests"] + bars.get("requests", 0),
                        error or ("partial" if missing else None)))
    return result
