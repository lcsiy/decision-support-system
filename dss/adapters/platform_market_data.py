"""平台日常运行行情适配器：本地批量仓 + 按需增量同步 + 盘中实时 fail-closed 合成。"""

from __future__ import annotations

from datetime import datetime, timedelta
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


class PlatformMarketDataAdapter:
    """为多策略平台生成带全量 features 与 index_state 的 MarketSnapshot。"""

    def __init__(
        self,
        warehouse: Warehouse,
        batch_client: Optional[TushareBatchClient] = None,
        *,
        sync_missing: bool = True,
        lookback_days: int = 400,
    ):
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
                adjustment="none",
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
        latest = _latest_table_date(self.warehouse, "breadth", "trade_date")
        if latest and latest >= target:
            return {"skipped": True, "latest": latest}
        if latest:
            sync_start = (datetime.strptime(latest, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
        else:
            sync_start = (datetime.strptime(target, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
        if sync_start > target:
            sync_start = target

        ensure_reference_data(
            self.warehouse,
            self.batch_client,
            start_date=(datetime.strptime(target, "%Y%m%d") - timedelta(days=400)).strftime("%Y%m%d"),
            end_date=target,
        )
        return self.batch_client.precompute_breadth(sync_start, target)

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
            adjustment="none",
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
    ) -> MarketSnapshot:
        """14:30 盘中实时合成：关键实时数据失败直接抛 DataUnavailable，不回退 T-1。"""
        if self.batch_client is None:
            raise DataUnavailable("realtime_price", f"no batch_client for intraday snapshot {trade_date}")

        stock_basic = _read_optional(self.warehouse, "stock_basic")
        if stock_basic is None or stock_basic.empty:
            stock_basic = self.batch_client.stock_basic("L")
        if stock_basic is None or stock_basic.empty:
            raise DataUnavailable("stock_basic", "stock_basic unavailable for intraday snapshot")

        all_codes = [str(c) for c in stock_basic["ts_code"].tolist() if is_main_board(str(c))]
        if codes:
            code_set = set(codes)
            target_codes = [c for c in all_codes if c in code_set]
        else:
            target_codes = all_codes
        if not target_codes:
            raise DataUnavailable("realtime_price", "no main-board codes available")

        quotes = self.batch_client.realtime_quotes(target_codes)
        # 校验实时行情日期新鲜度：非交易日/开盘前可能返回前一交易日快照，必须 fail-closed
        dated_values: List[str] = []
        for q in quotes.values():
            raw_d = str(q.get("date") or "").strip()
            if raw_d:
                try:
                    dated_values.append(normalize_date(raw_d))
                except Exception:  # noqa: BLE001
                    pass
        if dated_values:
            matching = sum(1 for d in dated_values if d == trade_date)
            if matching < max(1, len(dated_values) // 2):
                sample_date = max(set(dated_values), key=dated_values.count)
                raise DataUnavailable(
                    "realtime_price",
                    f"realtime quote date {sample_date} != {trade_date} (非交易日或未开盘)",
                )

        ratio = breadth_from_quotes(quotes, min_coverage=min(1000, max(1, len(target_codes) // 2)))
        if ratio is None:
            raise DataUnavailable("realtime_breadth", f"insufficient intraday breadth coverage ({len(quotes)})")

        # 注意：ts.get_realtime_quotes 查询上证指数必须传 "sh000001"，传 "000001.SH" 截断为 "000001" 会拿到平安银行
        idx_quotes = self.batch_client.realtime_quotes(["sh000001"])
        sh_q = idx_quotes.get("sh000001") or idx_quotes.get("000001.SH") or next(iter(idx_quotes.values()), None)
        if not sh_q or float(sh_q.get("price", 0) or 0) <= 500.0:
            raise DataUnavailable("realtime_index", "sh000001 realtime quote unavailable or invalid")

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
        sh_price = float(sh_q["price"])
        sh_pre = float(sh_q.get("pre_close") or sh_price)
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
        features = {str(r["ts_code"]): row_to_features(r) for _, r in today_panel.iterrows()}
        bars = self._bars_from_panel(today_panel, as_of=as_of, source="realtime", is_synthetic=True)
        return MarketSnapshot(
            as_of=as_of,
            trade_date=trade_date,
            source="realtime",
            adjustment="none",
            is_intraday=True,
            bars=bars,
            index_state=state,
            breadth={"up_ratio": ratio, "source": "realtime", "coverage": len(quotes), "as_of": as_of},
            features=features,
        )

    def snapshot(
        self,
        trade_date: str,
        as_of: Optional[str] = None,
        codes: Optional[Sequence[str]] = None,
    ) -> MarketSnapshot:
        target = normalize_date(trade_date)
        as_of = as_of or datetime.now().isoformat(timespec="seconds")

        if self.sync_missing and self.batch_client is not None and not self.warehouse.has("breadth", "trade_date", target):
            self.sync_up_to(target)

        if self.warehouse.has("daily", "trade_date", target):
            return self._snapshot_from_warehouse(target, as_of=as_of, codes=codes)

        return self._snapshot_intraday(target, as_of=as_of, codes=codes)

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
