"""平台日常运行行情适配器：本地批量仓 + 按需增量同步 + 盘中实时 fail-closed 合成。"""

from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from dss.analysis_engine.features import compute_feature_panel, row_to_features
from dss.application.regime_service import build_regime_snapshot
from dss.backtest.prepare import (
    build_regime_states,
    ensure_reference_data,
    load_panel_from_warehouse,
)
from dss.data_layer.batch_client import TushareBatchClient
from dss.data_layer.breadth import breadth_from_quotes
from dss.data_layer.data_status import DataStatus, DataUnavailable
from dss.data_layer.trading_calendar import normalize_date
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import Bar, MarketSnapshot
from dss.strategies.common import is_main_board


def _read_optional(warehouse: Warehouse, table: str, where: str = "", params=()) -> Optional[pd.DataFrame]:
    try:
        df = warehouse.read_df(table, where or None, params)
        return df if not df.empty else None
    except Exception:  # noqa: BLE001
        return None


def _latest_table_date(warehouse: Warehouse, table: str, col: str = "trade_date") -> Optional[str]:
    try:
        row = warehouse.conn.execute(f'SELECT MAX("{col}") FROM "{table}"').fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception:  # noqa: BLE001
        return None


def fresh_quote(q, day, cutoff):
    try:
        stamp = datetime.strptime(str(q["date"]).replace("-", "") + " " + q["time"], "%Y%m%d %H:%M:%S")
    except (KeyError, ValueError, TypeError):
        return False
    return stamp.strftime("%Y%m%d") == day and 0 <= (cutoff - stamp).total_seconds() <= 60


def trailing_correlations(rows, codes):
    if rows.empty or "pct_chg" not in rows:
        return {}
    returns = rows.pivot_table(index="trade_date", columns="ts_code", values="pct_chg")
    corr = returns.tail(60).corr(min_periods=20)
    return {f"{a}|{b}": float(corr.at[a, b]) for i, a in enumerate(codes)
            for b in codes[i+1:] if a in corr and b in corr and pd.notna(corr.at[a, b])}


class PlatformMarketDataAdapter:
    """为多策略平台生成带全量 features 与 index_state 的 MarketSnapshot。"""

    def __init__(
        self,
        warehouse: Warehouse,
        batch_client: Optional[TushareBatchClient] = None,
        *,
        sync_missing: bool = True,
        lookback_days: int = 400,
        clock=None,
    ):
        self.clock = clock or datetime.now
        self.warehouse = warehouse
        self.batch_client = batch_client
        self.sync_missing = bool(sync_missing)
        self.lookback_days = int(lookback_days)

    @staticmethod
    def _bars_from_panel(day_df: pd.DataFrame, as_of: str, source: str, is_synthetic: bool = False) -> Tuple[Bar, ...]:
        bars: List[Bar] = []
        for _, row in day_df.iterrows():
            bars.append(Bar(
                trade_date=str(row.get("trade_date", "")),
                open=float(row.get("open", 0) or 0),
                high=float(row.get("high", 0) or 0),
                low=float(row.get("low", 0) or 0),
                close=float(row.get("close", 0) or 0),
                volume=float(row.get("vol", row.get("volume", 0)) or 0),
                amount=float(row.get("amount", 0) or 0),
                pct_chg=float(row.get("pct_chg", 0) or 0),
                source=source,
                adjustment="reference_link",
                as_of=as_of,
                is_synthetic=is_synthetic,
                ts_code=str(row.get("ts_code", "")),
            ))
        return tuple(bars)

    def latest_warehouse_date(self) -> Optional[str]:
        return _latest_table_date(self.warehouse, "daily", "trade_date")

    def sync_up_to(self, trade_date: str) -> Dict[str, Any]:
        """将缺失的已完成交易日批量同步到本地仓（幂等）。"""
        if self.batch_client is None:
            return {"skipped": True, "reason": "no_batch_client"}
        target = normalize_date(trade_date)
        # 每次对照交易日历查缺，不能仅从最近一个成功日期往后追。
        sync_start = (datetime.strptime(target, "%Y%m%d") - timedelta(days=120)).strftime("%Y%m%d")
        ensure_reference_data(
            self.warehouse,
            self.batch_client,
            start_date=(datetime.strptime(target, "%Y%m%d") - timedelta(days=400)).strftime("%Y%m%d"),
            end_date=target,
        )
        result = self.batch_client.precompute_breadth(sync_start, target)
        # 盘中曾缓存的指数区间可能非空，但缺最后一个收盘日。
        completed = set(self.sessions(target)[-60:])
        for code in ("000001.SH", "000300.SH"):
            have = {r[0] for r in self.warehouse.conn.execute(
                "SELECT trade_date FROM index_daily WHERE ts_code=? AND trade_date<=?", (code, target))}
            missing = completed - have
            if missing:
                fresh = self.batch_client.index_daily(code, min(missing), target, force=True)
                if fresh is not None and not fresh.empty:
                    self.warehouse.upsert_df("index_daily", fresh, ("trade_date", "ts_code"))
        return result

    def sessions(self, date):
        days = set()
        for table, column, where in (("trade_cal", "cal_date", "is_open=1"),
                                     ("index_daily", "trade_date", "ts_code='000001.SH'")):
            if self.warehouse.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                days.update(r[0] for r in self.warehouse.conn.execute(
                    f"SELECT {column} FROM {table} WHERE {where} AND {column}<=?", (date,)))
        return sorted(days)

    def correlations(self, date, codes):
        if len(codes) < 2:
            return {}
        dates = [d for d in self.sessions(date) if d < date][-60:]
        if not dates:
            return {}
        rows = self.warehouse.read_daily(codes=codes, start_date=dates[0], end_date=dates[-1])
        return trailing_correlations(rows, codes)

    def check_history(self, date):
        days = [d for d in self.sessions(date) if d < date][-60:]
        if len(days) < 60:
            raise DataUnavailable("history", "不足 60 个历史交易日")
        for table in ("daily", "breadth", "daily_basic", "index_daily"):
            if table == "daily_basic" and not self.warehouse.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='daily_basic'").fetchone():
                continue
            filt = " AND ts_code='000001.SH'" if table == "index_daily" else ""
            if not self.warehouse.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                raise DataUnavailable(table, "历史表缺失")
            rows = self.warehouse.conn.execute(
                f"SELECT DISTINCT trade_date FROM {table} WHERE trade_date>=? AND trade_date<?" + filt,
                (days[0], date))
            missing = sorted(set(days) - {r[0] for r in rows})
            if missing:
                raise DataUnavailable(table, "历史交易日缺失 " + ",".join(missing))

    def _snapshot_from_warehouse(
        self,
        trade_date: str,
        as_of: str,
        codes: Optional[Sequence[str]] = None,
    ) -> MarketSnapshot:
        panel = load_panel_from_warehouse(
            self.warehouse, trade_date, trade_date, lookback_days=self.lookback_days,
        )
        if panel.empty:
            raise DataUnavailable("daily", f"warehouse feature panel empty for {trade_date}")
        if codes:
            code_set = set(codes)
            panel = panel[panel["ts_code"].astype(str).isin(code_set)].reset_index(drop=True)
        states = build_regime_states(panel, self.warehouse)
        state = states.get(
            trade_date,
            {
                "strategic_score": 0.0,
                "tactical_score": 0.0,
                "regime": "crisis",
                "breadth_today": 0.0,
                "breadth_thrust": False,
                "data_complete": False,
            },
        )
        features = {str(r["ts_code"]): row_to_features(r) for _, r in panel.iterrows()}
        bars = self._bars_from_panel(panel, as_of=as_of, source="warehouse", is_synthetic=False)
        return MarketSnapshot(
            as_of=as_of,
            trade_date=trade_date,
            source="warehouse",
            adjustment="reference_link",
            is_intraday=False,
            bars=bars,
            index_state=state,
            breadth={"up_ratio": state.get("breadth_today"), "source": "warehouse", "as_of": trade_date},
            features=features,
        )

    def _snapshot_intraday(
        self,
        trade_date: str,
        as_of: str,
        codes: Optional[Sequence[str]] = None,
        live_clock=False,
    ) -> MarketSnapshot:
        """14:30 盘中实时合成：关键实时数据失败直接抛 DataUnavailable，不回退 T-1。"""
        if self.batch_client is None:
            raise DataUnavailable("realtime_price", f"no batch_client for intraday snapshot {trade_date}")

        stock_basic = _read_optional(self.warehouse, "stock_basic")
        if stock_basic is None or stock_basic.empty:
            stock_basic = self.batch_client.stock_basic("L")
        if stock_basic is None or stock_basic.empty:
            raise DataUnavailable("stock_basic", "stock_basic unavailable for intraday snapshot")

        # 历史证券表含退市股，覆盖率分母只计当日仍上市的主板股票。
        for column, is_listing in (("list_date", True), ("delist_date", False)):
            if column in stock_basic:
                dates = stock_basic[column].fillna("").astype(str)
                stock_basic = stock_basic[(dates == "") | ((dates <= trade_date) if is_listing else (dates > trade_date))]
        all_codes = [str(c) for c in stock_basic["ts_code"].unique() if is_main_board(str(c))]
        if codes:
            code_set = set(codes)
            target_codes = [c for c in all_codes if c in code_set]
        else:
            target_codes = all_codes
        if not target_codes:
            raise DataUnavailable("realtime_price", "no main-board codes available")

        quotes = self.batch_client.realtime_quotes(target_codes)
        cutoff = pd.Timestamp(as_of)
        if cutoff.tzinfo:
            cutoff = cutoff.tz_convert("Asia/Shanghai").tz_localize(None)
        if live_clock:
            cutoff = pd.Timestamp(self.clock())

        # 校验实时行情日期新鲜度：非交易日/开盘前可能返回前一交易日快照，必须 fail-closed
        valid = {}
        requested = set(target_codes)
        for code, q in quotes.items():
            if code not in requested:
                continue
            try:
                if (fresh_quote(q, trade_date, cutoff)
                        and all(0 < float(q.get(k) or 0) < float("inf") for k in ("price", "pre_close"))):
                    valid[code] = q
            except (TypeError, ValueError, OverflowError):
                continue
        if not valid or len(valid) < len(requested) * 0.95:
            raise DataUnavailable("realtime_price", f"当日报价覆盖不足 {len(valid)}/{len(requested)}")
        quotes = valid
        ratio = breadth_from_quotes(quotes, min_coverage=min(1000, max(1, len(target_codes) // 2)))
        if ratio is None:
            raise DataUnavailable("realtime_breadth", f"insufficient intraday breadth coverage ({len(quotes)})")

        # 注意：ts.get_realtime_quotes 查询上证指数必须传 "sh000001"，传 "000001.SH" 截断为 "000001" 会拿到平安银行
        idx_quotes = self.batch_client.realtime_quotes(["sh000001"])
        try:
            bench = self.batch_client.realtime_quotes(["sh000300"])
        except DataUnavailable:
            bench = {}
        if live_clock:
            cutoff = pd.Timestamp(self.clock())
            as_of = cutoff.isoformat(timespec="seconds")
            if any(not fresh_quote(q, trade_date, cutoff) for q in quotes.values()):
                raise DataUnavailable("realtime_price", "等待指数时股票报价过期，请重试")
        sh_q = idx_quotes.get("sh000001") or idx_quotes.get("000001.SH") or idx_quotes.get("000001")
        try:
            sh_price = float((sh_q or {}).get("price") or 0)
            sh_pre = float((sh_q or {}).get("pre_close") or 0)
        except (TypeError, ValueError, OverflowError):
            sh_price = sh_pre = 0
        if not isfinite(sh_price) or sh_price <= 500.0 or not isfinite(sh_pre) or sh_pre <= 0:
            raise DataUnavailable("realtime_index", "sh000001 realtime quote unavailable or invalid")

        if not fresh_quote(sh_q, trade_date, cutoff):
            raise DataUnavailable("realtime_index", "指数报价过期或时点不符")

        # 组装当日合成日线（仅在内存，不污染历史 daily 表）
        synth_rows: List[Dict[str, Any]] = []
        intraday_st_codes: List[str] = []
        up_limit = down_limit = 0
        for code, q in quotes.items():
            price = float(q.get("price", 0) or 0)
            pre_close = float(q.get("pre_close", 0) or 0)
            if price <= 0 or pre_close <= 0:
                continue
            q_name = str(q.get("name") or "")
            if "ST" in q_name.upper() or "退" in q_name:
                intraday_st_codes.append(code)
            pct = (price / pre_close - 1.0) * 100.0
            if pct >= 9.8:
                up_limit += 1
            elif pct <= -9.8:
                down_limit += 1
            synth_rows.append({
                "trade_date": trade_date,
                "ts_code": code,
                "open": float(q.get("open", price) or price),
                "high": float(q.get("high", price) or price),
                "low": float(q.get("low", price) or price),
                "close": price,
                "pre_close": pre_close,
                "vol": float(q.get("volume", 0) or 0) / 100.0,
                "amount": float(q.get("amount", 0) or 0) / 1000.0,
                "pct_chg": round(pct, 4),
            })
        if not synth_rows:
            raise DataUnavailable("realtime_price", "no valid intraday rows synthesized")
        today_df = pd.DataFrame(synth_rows)

        start_ts = pd.Timestamp(trade_date) - pd.Timedelta(days=self.lookback_days)
        hist_start = start_ts.strftime("%Y%m%d")
        hist_daily = self.warehouse.read_daily(start_date=hist_start, end_date=trade_date)
        if not hist_daily.empty:
            hist_daily = hist_daily[
                (hist_daily["trade_date"].astype(str) < trade_date)
                & (hist_daily["ts_code"].astype(str).map(is_main_board))
            ]
        combined_daily = pd.concat([hist_daily, today_df], ignore_index=True, sort=False)

        basic = _read_optional(
            self.warehouse, "daily_basic", "trade_date >= ? AND trade_date <= ?", (hist_start, trade_date),
        )
        # 盘中当日尚无 daily_basic/stock_st，在内存中沿用最近已完成交易日（T-1）快照用于市值与 ST 过滤
        if basic is not None and not basic.empty and not (basic["trade_date"].astype(str) == trade_date).any():
            last_basic_date = str(basic["trade_date"].astype(str).max())
            carry_basic = basic[basic["trade_date"].astype(str) == last_basic_date].copy()
            carry_basic["trade_date"] = trade_date
            basic = pd.concat([basic, carry_basic], ignore_index=True, sort=False)

        stock_st = _read_optional(
            self.warehouse, "stock_st", "trade_date >= ? AND trade_date <= ?", (hist_start, trade_date),
        )
        st_frames: List[pd.DataFrame] = []
        if stock_st is not None and not stock_st.empty:
            st_frames.append(stock_st)
            if not (stock_st["trade_date"].astype(str) == trade_date).any():
                last_st_date = str(stock_st["trade_date"].astype(str).max())
                carry_st = stock_st[stock_st["trade_date"].astype(str) == last_st_date].copy()
                carry_st["trade_date"] = trade_date
                st_frames.append(carry_st)
        if intraday_st_codes:
            st_frames.append(pd.DataFrame([
                {"trade_date": trade_date, "ts_code": c} for c in intraday_st_codes
            ]))
        if st_frames:
            stock_st = pd.concat(st_frames, ignore_index=True, sort=False).drop_duplicates(["trade_date", "ts_code"])

        suspend = _read_optional(
            self.warehouse, "suspend", "trade_date >= ? AND trade_date <= ?", (hist_start, trade_date),
        )
        panel = compute_feature_panel(
            combined_daily,
            daily_basic_df=basic,
            stock_basic_df=stock_basic,
            stock_st_df=stock_st,
            suspend_df=suspend,
        )
        today_panel = panel[panel["trade_date"].astype(str) == trade_date].sort_values("ts_code").reset_index(drop=True)
        if today_panel.empty:
            raise DataUnavailable("daily", f"synthesized feature panel empty for {trade_date}")

        idx_df = _read_optional(self.warehouse, "index_daily", "ts_code = ?", ("000001.SH",))
        if idx_df is None or idx_df.empty:
            raise DataUnavailable("index_daily", "warehouse index_daily empty for 000001.SH")
        idx_df = idx_df[idx_df["trade_date"].astype(str) < trade_date].sort_values("trade_date").tail(259)
        idx_today = pd.DataFrame([{
            "trade_date": trade_date,
            "ts_code": "000001.SH",
            "open": float(sh_q.get("open") or sh_price),
            "high": float(sh_q.get("high") or sh_price),
            "low": float(sh_q.get("low") or sh_price),
            "close": sh_price,
            "pre_close": sh_pre,
            "pct_chg": round((sh_price / sh_pre - 1.0) * 100.0, 4) if sh_pre > 0 else 0.0,
        }])
        idx_full = pd.concat([idx_df, idx_today], ignore_index=True, sort=False)

        breadth_df = _read_optional(self.warehouse, "breadth")
        series: List[float] = []
        if breadth_df is not None and not breadth_df.empty:
            br = breadth_df[breadth_df["trade_date"].astype(str) < trade_date].sort_values("trade_date").tail(59)
            series = [float(x) for x in pd.to_numeric(br["up_ratio"], errors="coerce").dropna()]

        snap = build_regime_snapshot(
            idx_full,
            series,
            float(ratio),
            as_of=as_of,
            limit_up_count=up_limit,
            limit_down_count=down_limit,
        )
        idx_close = pd.to_numeric(idx_full["close"], errors="coerce").dropna()
        index_ret_20d = (
            float((idx_close.iloc[-1] / idx_close.iloc[-21] - 1) * 100)
            if len(idx_close) >= 21 else 0.0
        )
        state = {
            "strategic_score": snap.strategic_score,
            "tactical_score": snap.tactical_score,
            "regime": snap.base_regime,
            "breadth_today": snap.breadth_today,
            "breadth_thrust": snap.breadth_thrust,
            "data_complete": snap.data_complete,
            "index_ret_20d": index_ret_20d,
            "snapshot": snap,
        }
        try:
            quote = bench.get("sh000300") or bench.get("000300.SH") or bench.get("000300", {})
            if fresh_quote(quote, trade_date, cutoff):
                value = float(quote["price"])
                state["benchmark_close"] = value if isfinite(value) and value > 0 else None
        except (DataUnavailable, KeyError, ValueError, TypeError):
            state["benchmark_close"] = None
        features = {str(r["ts_code"]): row_to_features(r) for _, r in today_panel.iterrows()}
        # 保留个股原始报价时间，复盘时不能用指数时间或报告生成时间替代。
        for code, feature in features.items():
            feature["quote_time"] = str(quotes[code].get("time") or "")
        bars = self._bars_from_panel(today_panel, as_of=as_of, source="realtime", is_synthetic=True)
        return MarketSnapshot(
            as_of=as_of,
            trade_date=trade_date,
            source="realtime",
            adjustment="reference_link",
            is_intraday=True,
            bars=bars,
            index_state=state,
            breadth={"up_ratio": ratio, "source": "realtime", "coverage": len(quotes),
                     "requested": len(requested), "coverage_pct": round(100 * len(quotes) / len(requested), 2),
                     "quote_time": sh_q.get("time"), "as_of": as_of},
            features=features,
        )

    def snapshot(
        self,
        trade_date: str,
        as_of: Optional[str] = None,
        codes: Optional[Sequence[str]] = None,
    ) -> MarketSnapshot:
        target = normalize_date(trade_date)
        now = self.clock()
        live_clock = as_of is None
        as_of = as_of or now.isoformat(timespec="seconds")
        intraday = target == normalize_date(as_of) and "T" in as_of and as_of.split("T")[1][:5] < "15:00"
        if self.sync_missing and self.batch_client is not None:
            pending = target == normalize_date(as_of) and "T" in as_of and as_of.split("T")[1][:5] < "16:00"
            completed = (pd.Timestamp(target) - pd.Timedelta(days=1)).strftime("%Y%m%d") if pending else target
            self.sync_up_to(completed)
        self.check_history(target)

        if not intraday and self.warehouse.has("daily", "trade_date", target):
            if not self.warehouse.conn.execute(
                    "SELECT 1 FROM index_daily WHERE ts_code='000001.SH' AND trade_date=?", (target,)).fetchone():
                raise DataUnavailable("index_daily", "当日指数缺失")
            if not self.warehouse.has("breadth", "trade_date", target):
                raise DataUnavailable("breadth", "当日宽度缺失")
            return self._snapshot_from_warehouse(target, as_of=as_of, codes=codes)

        return self._snapshot_intraday(target, as_of=as_of, codes=codes, live_clock=live_clock)

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        if self.batch_client is None:
            raise DataUnavailable("realtime_price", "batch_client not configured")
        return self.batch_client.realtime_quotes(codes)

    def realtime_breadth(
        self,
        trade_date: str,
        codes: Optional[Sequence[str]] = None,
        min_coverage: int = 1000,
    ) -> Tuple[float, DataStatus]:
        if self.batch_client is None:
            raise DataUnavailable("realtime_breadth", "batch_client not configured")
        return self.batch_client.realtime_breadth(trade_date, codes=codes, min_coverage=min_coverage)

    def daily_history(self, ts_code: str, start_date: str, end_date: str) -> List[Bar]:
        df = self.warehouse.read_daily(codes=[ts_code], start_date=start_date, end_date=end_date)
        if df.empty:
            return []
        return list(self._bars_from_panel(df, as_of=end_date, source="warehouse", is_synthetic=False))

    def sector_map(self) -> Dict[str, str]:
        basic = _read_optional(self.warehouse, "stock_basic")
        if basic is None or basic.empty or "industry" not in basic.columns:
            return {}
        return {
            str(r["ts_code"]): str(r["industry"] or "unknown")
            for _, r in basic.iterrows()
        }

    def name_map(self) -> Dict[str, str]:
        basic = _read_optional(self.warehouse, "stock_basic")
        if basic is None or basic.empty or "name" not in basic.columns:
            return {}
        return {
            str(r["ts_code"]): str(r["name"] or r["ts_code"])
            for _, r in basic.iterrows()
        }
