"""批量特征计算：从本地日线 DataFrame 生成策略所需指标。

不访问 Tushare；回测/实盘共用同一套特征定义，避免双代码路径。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from dss.data_layer.data_status import DataUnavailable


def _rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.mask((loss == 0) & (gain > 0), 100.0)
    rsi = rsi.mask((loss == 0) & (gain == 0), 50.0)
    return rsi


def _rsi_series(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.mask((loss == 0) & (gain > 0), 100.0)
    rsi = rsi.mask((loss == 0) & (gain == 0), 50.0)
    return rsi


def compute_feature_panel(
    daily_df: pd.DataFrame,
    daily_basic_df: Optional[pd.DataFrame] = None,
    stock_basic_df: Optional[pd.DataFrame] = None,
    stock_st_df: Optional[pd.DataFrame] = None,
    suspend_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """全历史逐日特征面板（回测用），按 ts_code 分组滚动计算。

    只在本地内存计算；不访问网络。返回 (ts_code, trade_date) 粒度。
    """
    if daily_df is None or daily_df.empty:
        raise DataUnavailable("daily", "feature panel input empty")
    required = {"trade_date", "ts_code", "open", "high", "low", "close", "vol"}
    missing = required - set(daily_df.columns)
    if missing:
        raise DataUnavailable("daily", f"feature panel missing columns: {sorted(missing)}")

    df = daily_df.copy()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    if "amount" in df.columns:
        # Tushare daily amount 单位是千元，统一换算成元
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce") * 1000.0
    g = df.groupby("ts_code", sort=False, group_keys=False)

    prior = g["close"].shift(1)
    df["prev_close"] = prior
    invalid_reference = pd.Series(False, index=df.index)
    if "pre_close" in df:
        reference = pd.to_numeric(df["pre_close"], errors="coerce")
        valid = np.isfinite(reference) & (reference > 0)
        invalid_reference = ~valid.fillna(False)
        df["prev_close"] = reference.where(valid)
    # 用当日可知的参考昨收衔接历史价格。滚动窗口只向后看，指标最后还原到当日交易尺度。
    link = (prior / df["prev_close"]).where((prior > 0) & (df["prev_close"] > 0), 1.0)
    changed = link.ne(1.0)
    # 同一股票两次衔接之间共享不可变的历史事件序列。
    links = [None] * len(df)
    ends = df.groupby("ts_code", sort=False).size().cumsum().to_dict()
    history = ()
    previous = None
    indices = df.index[changed]
    for offset, i in enumerate(indices):
        code = df.at[i, "ts_code"]
        if code != previous:
            previous, history = code, ()
        history += ((df.at[i, "trade_date"], float(link.at[i])),)
        end = min(ends[code], indices[offset+1] if offset+1 < len(indices) else len(df))
        links[i:end] = [history] * (end - i)
    df["price_links"] = links
    scale = link.groupby(df["ts_code"]).cumprod()
    price_cols = ["open", "high", "low", "close", "prev_close"]
    raw = df[price_cols].copy()
    df[price_cols] = raw.mul(scale, axis=0)
    g = df.groupby("ts_code", sort=False, group_keys=False)
    df["pct_chg"] = (df["close"] / df["prev_close"] - 1) * 100
    for window in (5, 10, 20, 60):
        df[f"ma{window}"] = g["close"].transform(lambda s, w=window: s.rolling(w).mean())
    df["std20"] = g["close"].transform(lambda s: s.rolling(20).std())
    df["vol_ma20"] = g["vol"].transform(lambda s: s.rolling(20).mean())
    df["amount_ma20"] = g["amount"].transform(lambda s: s.rolling(20).mean()) if "amount" in df.columns else 0.0
    df["_tr"] = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["prev_close"]).abs(),
        (df["low"] - df["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = df.groupby("ts_code", sort=False)["_tr"].transform(
        lambda s: s.rolling(14).mean()
    )
    df["rsi6"] = g["close"].transform(lambda s: _rsi_series(s, 6))
    df["rsi2"] = g["close"].transform(lambda s: _rsi_series(s, 2))
    df["high_20"] = g["high"].transform(lambda s: s.rolling(20).max())
    df["swing_low_10"] = g["low"].transform(lambda s: s.rolling(10).min())
    df["prev_high"] = g["high"].shift(1)
    df["high_now"] = df["high"]
    df["close_pos"] = np.where(
        df["high"] > df["low"],
        (df["close"] - df["low"]) / (df["high"] - df["low"]),
        0.5,
    )
    df["bias20"] = np.where(df["ma20"] > 0, (df["close"] / df["ma20"] - 1) * 100, None)
    df["boll_lower"] = df["ma20"] - 2 * df["std20"]
    df["ret_5d"] = g["close"].transform(lambda s: (s / s.shift(5) - 1) * 100)
    df["ret_20d"] = g["close"].transform(lambda s: (s / s.shift(20) - 1) * 100)
    df["vol_ratio"] = np.where(df["vol_ma20"] > 0, df["vol"] / df["vol_ma20"], None)
    for column in ("ma5", "ma10", "ma20", "ma60", "std20", "_tr", "atr14",
                   "high_20", "swing_low_10", "prev_high", "high_now", "boll_lower"):
        df[column] = df[column] / scale
    df[price_cols] = raw
    df["is_limit_up"] = (df["pct_chg"] >= 9.7) & (df["high"] == df["close"])
    df["is_one_word"] = df["is_limit_up"] & (df["high"] == df["low"])
    df["stale"] = invalid_reference
    df["data_gap"] = np.where(invalid_reference, "invalid_pre_close", "")

    if daily_basic_df is not None and not daily_basic_df.empty:
        basic = daily_basic_df[["trade_date", "ts_code", "total_mv", "circ_mv"]].copy()
        basic["trade_date"] = basic["trade_date"].astype(str)
        df = df.merge(basic, on=["trade_date", "ts_code"], how="left", suffixes=("", "_basic"))
    else:
        df["total_mv"] = 0.0
        df["circ_mv"] = 0.0

    if stock_basic_df is not None and not stock_basic_df.empty:
        columns = ["ts_code", "name", "list_date"]
        if "industry" in stock_basic_df:
            columns.append("industry")
        names = stock_basic_df[columns].drop_duplicates("ts_code")
        df = df.merge(names, on="ts_code", how="left")
    else:
        df["name"] = df["ts_code"]
        df["list_date"] = ""
    df["listed_days"] = (
        pd.to_datetime(df["trade_date"], format="%Y%m%d", errors="coerce")
        - pd.to_datetime(df["list_date"], format="%Y%m%d", errors="coerce")
    ).dt.days

    if stock_st_df is not None and not stock_st_df.empty:
        st = stock_st_df[["trade_date", "ts_code"]].copy()
        st["trade_date"] = st["trade_date"].astype(str)
        st["is_st"] = True
        df = df.merge(st, on=["trade_date", "ts_code"], how="left")
        df["is_st"] = df["is_st"].fillna(False).astype(bool)
    else:
        df["is_st"] = False

    if suspend_df is not None and not suspend_df.empty:
        sp = suspend_df[["trade_date", "ts_code"]].copy()
        sp["trade_date"] = sp["trade_date"].astype(str)
        sp["suspended"] = True
        df = df.merge(sp, on=["trade_date", "ts_code"], how="left")
        df["suspended"] = df["suspended"].fillna(False).astype(bool)
    else:
        df["suspended"] = False

    df["in_earnings_window"] = False
    df["in_unlock_window"] = False
    df["earnings_ann_date"] = ""
    df["unlock_date"] = ""
    return df


def row_to_features(row: pd.Series) -> Dict[str, Any]:
    def _num(key):
        value = row.get(key)
        try:
            value = float(value)
            return value if np.isfinite(value) else None
        except (TypeError, ValueError):
            return None

    return {
        "trade_date": str(row.get("trade_date", "")),
        "price_links": row.get("price_links") or (),
        "stale": bool(row.get("stale", False)),
        "open": _num("open"), "high": _num("high"), "low": _num("low"),
        "close": _num("close"), "pct_chg": _num("pct_chg"),
        "ma5": _num("ma5"), "ma10": _num("ma10"), "ma20": _num("ma20"), "ma60": _num("ma60"),
        "atr14": _num("atr14"), "rsi6": _num("rsi6"), "rsi2": _num("rsi2"),
        "vol": _num("vol"), "vol_ma20": _num("vol_ma20"), "vol_ratio": _num("vol_ratio"),
        "amount": _num("amount"), "amount_ma20": _num("amount_ma20"),
        "close_pos": _num("close_pos"), "prev_high": _num("prev_high"),
        "high_20": _num("high_20"), "swing_low_10": _num("swing_low_10"),
        "bias20": _num("bias20"), "boll_lower": _num("boll_lower"),
        "ret_5d": _num("ret_5d"), "ret_20d": _num("ret_20d"),
        "is_limit_up": bool(row.get("is_limit_up", False)),
        "is_one_word": bool(row.get("is_one_word", False)),
        "is_st": bool(row.get("is_st", False)),
        "suspended": bool(row.get("suspended", False)),
        "total_mv": _num("total_mv") or 0.0,
        "listed_days": int(row["listed_days"]) if pd.notna(row.get("listed_days")) else None,
        "in_earnings_window": bool(row.get("in_earnings_window", False)),
        "in_unlock_window": bool(row.get("in_unlock_window", False)),
        "earnings_ann_date": str(row.get("earnings_ann_date", "") or ""),
        "unlock_date": str(row.get("unlock_date", "") or ""),
        "data_gap": str(row.get("data_gap", "") or ""),
        "name": str(row.get("name", "") or ""),
    }


def compute_features(
    daily_df: pd.DataFrame,
    as_of: str,
) -> Dict[str, Dict[str, Any]]:
    """按股票分组计算最新特征；返回 {ts_code: features}。"""
    if daily_df is None or daily_df.empty:
        raise DataUnavailable("daily", "feature input empty")
    required = {"trade_date", "ts_code", "open", "high", "low", "close", "vol"}
    missing = required - set(daily_df.columns)
    if missing:
        raise DataUnavailable("daily", f"feature input missing columns: {sorted(missing)}")

    df = daily_df.copy()
    as_of_digits = "".join(ch for ch in str(as_of).strip()[:10] if ch.isdigit())
    as_of_key = as_of_digits[:8] if len(as_of_digits) >= 8 else str(as_of)
    df["trade_date"] = df["trade_date"].astype(str).map(
        lambda v: ("".join(ch for ch in v.strip()[:10] if ch.isdigit())[:8] or v)
    )
    df = df[df["trade_date"] <= as_of_key]
    if df.empty:
        raise DataUnavailable("daily", f"no rows <= {as_of}")

    latest_date = df["trade_date"].max()
    stale = latest_date != as_of_key
    features: Dict[str, Dict[str, Any]] = {}

    for ts_code, group in df.groupby("ts_code", sort=False):
        g = group.sort_values("trade_date").reset_index(drop=True)
        if len(g) < 20:
            continue
        close = pd.to_numeric(g["close"], errors="coerce")
        high = pd.to_numeric(g["high"], errors="coerce")
        low = pd.to_numeric(g["low"], errors="coerce")
        open_ = pd.to_numeric(g["open"], errors="coerce")
        vol = pd.to_numeric(g["vol"], errors="coerce")
        # Tushare daily amount 单位是千元，统一换算成元
        amount = pd.to_numeric(g.get("amount", pd.Series(0, index=g.index)), errors="coerce") * 1000.0

        ma5 = close.rolling(5).mean()
        ma10 = close.rolling(10).mean()
        ma20 = close.rolling(20).mean()
        ma60 = close.rolling(60).mean()
        std20 = close.rolling(20).std()
        vol_ma20 = vol.rolling(20).mean()
        atr = pd.concat([
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs(),
        ], axis=1).max(axis=1).rolling(14).mean()
        rsi6 = _rsi(close, 6)
        rsi2 = _rsi(close, 2)
        prev_close = close.shift()
        pct_chg = (close / prev_close - 1) * 100
        current = g.iloc[-1]
        current_pct = float(pct_chg.iloc[-1]) if pd.notna(pct_chg.iloc[-1]) else 0.0
        high_now = float(high.iloc[-1])
        low_now = float(low.iloc[-1])
        close_now = float(close.iloc[-1])
        range_pos = (close_now - low_now) / (high_now - low_now) if high_now > low_now else 0.5
        limit_up = bool(current_pct >= 9.7 and abs(high_now - close_now) < 1e-6)
        one_word = bool(limit_up and abs(high_now - low_now) < 1e-6)

        list_date = str(current.get("list_date", "") or "")
        listed_days = None
        if len(list_date) == 8 and list_date.isdigit():
            try:
                listed_days = (pd.Timestamp(as_of_key) - pd.Timestamp(list_date)).days
            except Exception:
                listed_days = None

        features[str(ts_code)] = {
            "trade_date": str(current["trade_date"]),
            "stale": stale,
            "open": float(open_.iloc[-1]),
            "high": high_now,
            "low": low_now,
            "close": close_now,
            "pct_chg": current_pct,
            "ma5": float(ma5.iloc[-1]) if pd.notna(ma5.iloc[-1]) else None,
            "ma10": float(ma10.iloc[-1]) if pd.notna(ma10.iloc[-1]) else None,
            "ma20": float(ma20.iloc[-1]) if pd.notna(ma20.iloc[-1]) else None,
            "ma60": float(ma60.iloc[-1]) if pd.notna(ma60.iloc[-1]) else None,
            "atr14": float(atr.iloc[-1]) if pd.notna(atr.iloc[-1]) else None,
            "rsi6": float(rsi6.iloc[-1]) if pd.notna(rsi6.iloc[-1]) else None,
            "rsi2": float(rsi2.iloc[-1]) if pd.notna(rsi2.iloc[-1]) else None,
            "vol": float(vol.iloc[-1]),
            "vol_ma20": float(vol_ma20.iloc[-1]) if pd.notna(vol_ma20.iloc[-1]) else None,
            "vol_ratio": float(vol.iloc[-1] / vol_ma20.iloc[-1]) if pd.notna(vol_ma20.iloc[-1]) and vol_ma20.iloc[-1] > 0 else None,
            "amount": float(amount.iloc[-1]),
            "amount_ma20": float(amount.rolling(20).mean().iloc[-1]) if pd.notna(amount.rolling(20).mean().iloc[-1]) else None,
            "close_pos": float(range_pos),
            "prev_high": float(high.iloc[-2]) if len(high) >= 2 else None,
            "high_20": float(high.tail(20).max()),
            "swing_low_10": float(low.tail(10).min()),
            "bias20": float((close_now / ma20.iloc[-1] - 1) * 100) if pd.notna(ma20.iloc[-1]) and ma20.iloc[-1] else None,
            "boll_lower": float(ma20.iloc[-1] - 2 * std20.iloc[-1]) if pd.notna(std20.iloc[-1]) else None,
            "ret_5d": float((close_now / close.iloc[-6] - 1) * 100) if len(close) >= 6 else None,
            "ret_20d": float((close_now / close.iloc[-21] - 1) * 100) if len(close) >= 21 else None,
            "is_limit_up": limit_up,
            "is_one_word": one_word,
            "is_st": bool(current.get("is_st", False)),
            "suspended": bool(current.get("suspended", False)),
            "total_mv": float(current.get("total_mv", 0) or 0),
            "listed_days": listed_days,
            "in_earnings_window": bool(current.get("in_earnings_window", False)),
            "in_unlock_window": bool(current.get("in_unlock_window", False)),
            "earnings_ann_date": str(current.get("earnings_ann_date", "") or ""),
            "unlock_date": str(current.get("unlock_date", "") or ""),
            "data_gap": str(current.get("data_gap", "") or ""),
            "name": str(current.get("name", "") or ""),
        }
    if not features:
        raise DataUnavailable("daily", "no stock has enough history for features")
    return features
