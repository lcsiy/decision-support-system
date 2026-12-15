"""仅补齐指定交易日行情。盘后首次查询和延迟重试走同一入口。"""
from math import isfinite

import pandas as pd

from dss.data_layer.breadth import breadth_from_daily

INDICES = ("000001.SH", "000300.SH")


def sync_calendar(warehouse, client, day):
    """完整校验后再落库。即使收盘价尚未发布也能计算交易日。"""
    dates = pd.date_range(end=pd.to_datetime(day, format="%Y%m%d"), periods=31).strftime("%Y%m%d")
    cal = client.trade_cal(dates[0], day, force=True)[["cal_date", "is_open"]].copy()
    cal["cal_date"] = cal.cal_date.astype(str)
    cal["is_open"] = pd.to_numeric(cal.is_open, errors="coerce")
    if (not cal.cal_date.is_unique or set(cal.cal_date) != set(dates)
            or not cal.is_open.isin([0, 1]).all()):
        raise ValueError("交易日历存在缺口或状态无效")
    cal["is_open"] = cal.is_open.astype(int)
    warehouse.upsert_df("trade_cal", cal, ("cal_date",))
    return bool(cal.loc[cal.cal_date == day, "is_open"].iloc[0])


def refresh_symbols(warehouse, client):
    """按证券代码更新上市及退市记录，不删除历史证券。"""
    listed, retired = (client.stock_basic(list_status=s, force=True) for s in ("L", "D"))
    if listed.empty or retired.empty or not retired.delist_date.astype(str).str.fullmatch(r"\d{8}").all():
        raise ValueError("在市或退市清单不完整")
    frame = pd.concat([listed, retired], ignore_index=True)
    if frame.ts_code.isna().any() or not frame.ts_code.is_unique:
        raise ValueError("证券清单缺少代码或状态冲突")
    if warehouse.conn.execute("SELECT 1 FROM sqlite_master WHERE name='stock_basic'").fetchone():
        old = {r[0] for r in warehouse.conn.execute(
            "SELECT ts_code FROM stock_basic WHERE COALESCE(delist_date,'')=''")}
        if len(old.intersection(frame.ts_code)) < .98 * len(old):
            raise ValueError("证券清单覆盖不足")
    warehouse.upsert_df("stock_basic", frame, ("ts_code",))
    return {"listed": len(listed), "retired": len(retired)}


def _complete(warehouse, client, day, count, reused):
    # 涨跌停列表等数据可能晚于日线发布，重复运行时补齐仍缺的表。
    counts = client.batch_ingest_daily(day)
    pending = [name for name in ("adj_factor", "moneyflow") if not counts.get(name)]
    empty = [name for name in ("limit_list", "stock_st") if not counts.get(name)]
    return dict(status="complete", date=day, coverage=count, reused=reused,
                pending_auxiliary=pending, empty_auxiliary=empty)


def _ready(frame, day):
    if frame.empty or not {"trade_date", "ts_code", "close"} <= set(frame.columns):
        return False
    prices = pd.to_numeric(frame.close, errors="coerce")
    return (frame.trade_date.astype(str).eq(day).all() and frame.ts_code.notna().all()
            and frame.ts_code.is_unique and prices.map(isfinite).all() and prices.gt(0).all())


def _consistent(warehouse, day, n):
    stocks = warehouse.read_df("daily", "trade_date=?", (day,))
    sizes = warehouse.read_df("daily_basic", "trade_date=?", (day,))
    return (len(stocks) == n and _ready(stocks, day) and _ready(sizes, day)
            and set(stocks.ts_code) == set(sizes.ts_code)
            and pd.to_numeric(stocks.pct_chg, errors="coerce").map(isfinite).all())


def sync_day(warehouse, client, day):
    db = warehouse.conn
    if warehouse.has("breadth", "trade_date", day):
        if (all(warehouse.has(t, "trade_date", day) for t in ("daily", "daily_basic", "index_daily"))
                and db.execute("""SELECT count(DISTINCT ts_code) FROM index_daily
                     WHERE trade_date=? AND ts_code IN (?,?) AND close>0""", (day, *INDICES)).fetchone()[0] == 2):
            n = db.execute("SELECT coverage FROM breadth WHERE trade_date=?", (day,)).fetchone()[0]
            if n and n >= 100 and _consistent(warehouse, day, n):
                return _complete(warehouse, client, day, n, True)
    # 不复用盘中未完整发布的缓存，所有必需截面就绪后才写入完成标记。
    daily = client.daily_by_date(day, force=True)
    ratio = breadth_from_daily(daily)
    if ratio is None or not _ready(daily, day) or not pd.to_numeric(daily.pct_chg, errors="coerce").map(isfinite).all():
        return dict(status="pending", date=day, dataset="daily")
    previous = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='breadth'").fetchone():
        previous = db.execute("SELECT coverage FROM breadth WHERE trade_date<? AND coverage>0 ORDER BY trade_date DESC LIMIT 1",
                              (day,)).fetchone()
    if previous:
        sufficient = len(daily) >= .98 * previous[0]
    else:
        # 首次建库时日线和市值可能同时只返回同一批部分数据，额外核对在市清单。
        listed = client.stock_basic(list_status="L", force=True)
        expected = set(listed.loc[listed.list_date.astype(str) <= day, "ts_code"]) if not listed.empty else set()
        sufficient = bool(expected) and len(expected.intersection(daily.ts_code)) >= .98 * len(expected)
    if not sufficient:
        return dict(status="pending", date=day, dataset="daily coverage")
    basic = client.daily_basic_by_date(day, force=True)
    if not _ready(basic, day) or set(basic.ts_code) != set(daily.ts_code):
        return dict(status="pending", date=day, dataset="daily_basic")
    indices = []
    for code in INDICES:
        frame = client.index_daily(code, day, day, force=True)
        if not _ready(frame, day) or list(frame.ts_code) != [code]:
            return dict(status="pending", date=day, dataset=code)
        indices.append(frame)
    for table, frame in (("daily", daily), ("daily_basic", basic), ("index_daily", pd.concat(indices))):
        warehouse.upsert_df(table, frame, ("trade_date", "ts_code"))
    result = _complete(warehouse, client, day, len(daily), False)
    if not _consistent(warehouse, day, len(daily)):
        return dict(status="pending", date=day, dataset="daily / daily_basic")
    warehouse.upsert_df("breadth", pd.DataFrame([dict(trade_date=day, up_ratio=ratio,
                        coverage=len(daily), source="daily", as_of=day)]), ("trade_date",))
    return result
