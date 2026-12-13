"""批量优先的 Tushare 数据客户端 + 本地仓 + 限流/缓存。

原则：
- 生产路径按 trade_date/period/日期区间批量取全市场，不逐股循环。
- 关键实时数据（realtime_quotes/realtime_breadth）失败直接抛 DataUnavailable，
  不缓存、不回退 T-1。
- 历史批量数据可缓存/落仓，回测/信号从本地读。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Sequence

import pandas as pd
import tushare as ts

from dss.config import Config
from dss.data_layer.breadth import breadth_from_daily, breadth_from_quotes, breadth_status
from dss.data_layer.data_status import (
    DataStatus,
    DataUnavailable,
    PermissionMissing,
    StaleDataError,
)
from dss.data_layer.rate_limiter import TokenBucket
from dss.data_layer.warehouse import Warehouse

_PERMISSION_TOKENS = ("权限", "40203", "积分", "没有访问", "无权")
_TRANSIENT_TOKENS = ("timeout", "超时", "429", "频繁", "频率", "connection", "reset", "temporarily", "繁忙")


@dataclass(frozen=True)
class ApiConfig:
    calls_per_minute: int = 120
    min_interval: float = 0.0
    max_retries: int = 3
    backoff_base: float = 0.5


_DEFAULT_CONFIGS = {
    "daily": ApiConfig(200),
    "daily_basic": ApiConfig(200),
    "adj_factor": ApiConfig(200),
    "moneyflow": ApiConfig(200),
    "limit_list_d": ApiConfig(200),
    "suspend_d": ApiConfig(200),
    "stock_st": ApiConfig(200),
    "stock_basic": ApiConfig(60),
    "trade_cal": ApiConfig(60),
    "namechange": ApiConfig(60),
    "share_float": ApiConfig(60),
    "disclosure_date": ApiConfig(60),
    "income_vip": ApiConfig(60),
    "fina_indicator_vip": ApiConfig(60),
    "index_daily": ApiConfig(120),
    "stk_mins": ApiConfig(120),
    "ths_hot": ApiConfig(60),
    "realtime": ApiConfig(120),
}


class TushareBatchClient:
    def __init__(
        self,
        token: Optional[str] = None,
        pro: Any = None,
        warehouse: Optional[Warehouse] = None,
        cache_dir: Optional[Path] = None,
        configs: Optional[Dict[str, ApiConfig]] = None,
        realtime_quote_fn: Optional[Callable] = None,
        realtime_batch_size: int = 500,
    ):
        self.token = token or Config.TUSHARE_TOKEN
        self.pro = pro or ts.pro_api(self.token)
        self.warehouse = warehouse or Warehouse(Config.DATA_DIR / "warehouse" / "market.db")
        self.cache_dir = Path(cache_dir) if cache_dir else (Config.DATA_DIR / "cache" / "tushare")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.configs = {**_DEFAULT_CONFIGS, **(configs or {})}
        self.realtime_quote_fn = realtime_quote_fn or ts.get_realtime_quotes
        if realtime_batch_size < 1:
            raise ValueError("realtime_batch_size 必须 >=1")
        self.realtime_batch_size = int(realtime_batch_size)
        self._buckets: Dict[str, TokenBucket] = {}
        self.call_counts: Dict[str, int] = {}

    # ------------------------------------------------------------------
    # 限流/缓存/错误分类
    # ------------------------------------------------------------------
    def _bucket(self, api: str) -> TokenBucket:
        if api not in self._buckets:
            cfg = self.configs.get(api, ApiConfig())
            self._buckets[api] = TokenBucket(
                calls_per_minute=cfg.calls_per_minute,
                min_interval=cfg.min_interval,
            )
        return self._buckets[api]

    def _cache_path(self, api: str, kwargs: Dict[str, Any]) -> Path:
        raw = json.dumps({"api": api, "kwargs": kwargs}, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{api}_{digest}.pkl"

    def _read_cache(self, api: str, kwargs: Dict[str, Any]) -> Optional[pd.DataFrame]:
        path = self._cache_path(api, kwargs)
        if not path.exists():
            return None
        try:
            return pd.read_pickle(path)
        except Exception:
            return None

    def _write_cache(self, api: str, kwargs: Dict[str, Any], df: pd.DataFrame) -> None:
        try:
            df.to_pickle(self._cache_path(api, kwargs))
        except Exception:
            pass

    @staticmethod
    def _classify_error(exc: Exception) -> str:
        msg = str(exc)
        if any(tok in msg for tok in _PERMISSION_TOKENS):
            return "permission"
        if any(tok in msg.lower() or tok in msg for tok in _TRANSIENT_TOKENS):
            return "transient"
        return "other"

    def call(
        self,
        api: str,
        fn: Callable[[], Optional[pd.DataFrame]],
        *,
        force: bool = False,
        use_cache: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        if use_cache and not force:
            cached = self._read_cache(api, kwargs)
            if cached is not None and not cached.empty:
                return cached

        cfg = self.configs.get(api, ApiConfig())
        self._bucket(api).acquire()
        self.call_counts[api] = self.call_counts.get(api, 0) + 1
        attempt = 0
        while True:
            try:
                df = fn()
                if df is None:
                    df = pd.DataFrame()
                if use_cache and not df.empty:
                    self._write_cache(api, kwargs, df)
                return df
            except Exception as exc:  # noqa: BLE001
                kind = self._classify_error(exc)
                if kind == "permission":
                    raise PermissionMissing(api, str(exc)[:300]) from exc
                if kind == "transient" and attempt < cfg.max_retries:
                    time.sleep(cfg.backoff_base * (2 ** attempt))
                    attempt += 1
                    self._bucket(api).acquire()
                    self.call_counts[api] = self.call_counts.get(api, 0) + 1
                    continue
                raise DataUnavailable(api, str(exc)[:300]) from exc

    # ------------------------------------------------------------------
    # 全市场按日批量
    # ------------------------------------------------------------------
    def daily_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("daily", lambda: self.pro.daily(trade_date=trade_date), force=force, trade_date=trade_date)

    def daily_by_code(self, ts_code: str, start_date: str, end_date: str, force: bool = False) -> pd.DataFrame:
        """单只股票历史：一次请求一段区间，不按天循环。"""
        return self.call(
            "daily",
            lambda: self.pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date),
            force=force,
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
        )

    def daily_basic_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("daily_basic", lambda: self.pro.daily_basic(trade_date=trade_date), force=force, trade_date=trade_date)

    def adj_factor_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("adj_factor", lambda: self.pro.adj_factor(trade_date=trade_date), force=force, trade_date=trade_date)

    def moneyflow_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("moneyflow", lambda: self.pro.moneyflow(trade_date=trade_date), force=force, trade_date=trade_date)

    def limit_list_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("limit_list_d", lambda: self.pro.limit_list_d(trade_date=trade_date), force=force, trade_date=trade_date)

    def suspend_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("suspend_d", lambda: self.pro.suspend_d(trade_date=trade_date), force=force, trade_date=trade_date)

    def stock_st_by_date(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("stock_st", lambda: self.pro.stock_st(trade_date=trade_date), force=force, trade_date=trade_date)

    # ------------------------------------------------------------------
    # 基础/区间/报告期批量
    # ------------------------------------------------------------------
    def stock_basic(self, list_status: str = "L", force: bool = False) -> pd.DataFrame:
        return self.call(
            "stock_basic",
            lambda: self.pro.stock_basic(list_status=list_status, fields="ts_code,name,industry,list_date,delist_date"),
            force=force,
            list_status=list_status,
        )

    def trade_cal(self, start_date: str, end_date: str, exchange: str = "SSE", force: bool = False) -> pd.DataFrame:
        return self.call(
            "trade_cal",
            lambda: self.pro.trade_cal(exchange=exchange, start_date=start_date, end_date=end_date),
            force=force,
            start_date=start_date,
            end_date=end_date,
            exchange=exchange,
        )

    def namechange_range(self, start_date: str, end_date: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "namechange",
            lambda: self.pro.namechange(start_date=start_date, end_date=end_date),
            force=force,
            start_date=start_date,
            end_date=end_date,
        )

    def share_float_range(self, start_date: str, end_date: str, force: bool = False) -> pd.DataFrame:
        # Tushare 单次最多约 6000 行；调用方应按月/季分段
        return self.call(
            "share_float",
            lambda: self.pro.share_float(start_date=start_date, end_date=end_date),
            force=force,
            start_date=start_date,
            end_date=end_date,
        )

    def disclosure_by_end_date(self, end_date: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "disclosure_date",
            lambda: self.pro.disclosure_date(end_date=end_date),
            force=force,
            end_date=end_date,
        )

    def income_vip_by_period(self, period: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "income_vip",
            lambda: self.pro.income_vip(period=period),
            force=force,
            period=period,
        )

    def fina_vip_by_period(self, period: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "fina_indicator_vip",
            lambda: self.pro.fina_indicator_vip(period=period),
            force=force,
            period=period,
        )

    def index_daily(self, ts_code: str, start_date: str, end_date: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "index_daily",
            lambda: self.pro.index_daily(ts_code=ts_code, start_date=start_date, end_date=end_date),
            force=force,
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
        )

    def ths_hot(self, trade_date: str, force: bool = False) -> pd.DataFrame:
        return self.call("ths_hot", lambda: self.pro.ths_hot(trade_date=trade_date), force=force, trade_date=trade_date)

    def stk_mins(self, ts_code: str, freq: str, start_date: str, end_date: str, force: bool = False) -> pd.DataFrame:
        return self.call(
            "stk_mins",
            lambda: self.pro.stk_mins(ts_code=ts_code, freq=freq, start_date=start_date, end_date=end_date),
            force=force,
            ts_code=ts_code,
            freq=freq,
            start_date=start_date,
            end_date=end_date,
        )

    def stk_mins_for_codes(
        self,
        codes: Sequence[str],
        freq: str,
        start_date: str,
        end_date: str,
        max_codes: int = 50,
    ) -> Dict[str, pd.DataFrame]:
        """分钟线只允许持仓/候选的小集合，禁止全市场逐股循环。"""
        codes = [str(c) for c in codes]
        if len(codes) > max_codes:
            raise ValueError(
                f"stk_mins 仅允许 <= {max_codes} 只（持仓/候选），收到 {len(codes)} 只"
            )
        return {
            code: self.stk_mins(code, freq, start_date, end_date)
            for code in codes
        }

    # ------------------------------------------------------------------
    # 实时（关键数据：失败即抛错，不缓存、不回退）
    # ------------------------------------------------------------------
    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        codes = [str(c) for c in codes]
        if not codes:
            raise DataUnavailable("realtime_price", "empty code list")
        short_to_full = {}
        for code in codes:
            short = code.split(".")[0]
            short_to_full[short] = code

        result: Dict[str, Dict[str, Any]] = {}
        shorts = list(short_to_full)
        for start in range(0, len(shorts), self.realtime_batch_size):
            batch = shorts[start:start + self.realtime_batch_size]
            self._bucket("realtime").acquire()
            self.call_counts["realtime"] = self.call_counts.get("realtime", 0) + 1
            try:
                raw = self.realtime_quote_fn(batch)
            except Exception as exc:  # noqa: BLE001
                raise DataUnavailable("realtime_price", str(exc)[:300]) from exc
            if raw is None or getattr(raw, "empty", True):
                raise DataUnavailable(
                    "realtime_price",
                    f"empty realtime response for batch of {len(batch)}",
                )
            batch_result: Dict[str, Dict[str, Any]] = {}
            if isinstance(raw, dict):
                for key, value in raw.items():
                    full = short_to_full.get(str(key), str(key))
                    if isinstance(value, dict):
                        batch_result[full] = dict(value)
            else:
                for _, row in raw.iterrows():
                    data = row.to_dict()
                    short = str(data.get("code", ""))
                    full = short_to_full.get(short, short)
                    batch_result[full] = data
            if not batch_result:
                raise DataUnavailable("realtime_price", "no usable realtime rows")
            result.update(batch_result)
        return result

    def realtime_breadth(
        self,
        trade_date: str,
        codes: Optional[Sequence[str]] = None,
        min_coverage: int = 1000,
    ) -> tuple[float, DataStatus]:
        if codes is None:
            basic = self.stock_basic("L")
            if basic is None or basic.empty:
                raise DataUnavailable("realtime_breadth", "stock_basic empty")
            codes = [
                str(c) for c in basic["ts_code"].tolist()
                if str(c).endswith((".SH", ".SZ"))
            ]
        quotes = self.realtime_quotes(codes)
        ratio = breadth_from_quotes(quotes, min_coverage=min_coverage)
        if ratio is None:
            raise DataUnavailable(
                "realtime_breadth",
                f"coverage<{min_coverage} (got {len(quotes)})",
            )
        status = breadth_status(
            ratio,
            as_of=trade_date,
            source="realtime",
            coverage=len(quotes),
        )
        return ratio, status

    # ------------------------------------------------------------------
    # 落仓/预计算
    # ------------------------------------------------------------------
    def batch_ingest_daily(self, trade_date: str, force: bool = False) -> Dict[str, int]:
        datasets = {
            "daily": (self.daily_by_date, ("trade_date", "ts_code")),
            "daily_basic": (self.daily_basic_by_date, ("trade_date", "ts_code")),
            "adj_factor": (self.adj_factor_by_date, ("trade_date", "ts_code")),
            "moneyflow": (self.moneyflow_by_date, ("trade_date", "ts_code")),
            "limit_list": (self.limit_list_by_date, ("trade_date", "ts_code")),
            "suspend": (self.suspend_by_date, ("trade_date", "ts_code")),
            "stock_st": (self.stock_st_by_date, ("trade_date", "ts_code")),
        }
        counts: Dict[str, int] = {}
        for table, (fetcher, keys) in datasets.items():
            if self.warehouse.has(table, "trade_date", trade_date) and not force:
                counts[table] = int(self.warehouse.read_df(table, "trade_date = ?", (trade_date,)).shape[0])
                continue
            df = fetcher(trade_date, force=force)
            counts[table] = self.warehouse.upsert_df(table, df, keys) if not df.empty else 0
        return counts

    def precompute_breadth(
        self,
        start_date: str,
        end_date: str,
        force: bool = False,
        limit: Optional[int] = None,
    ) -> Dict[str, int]:
        cal = self.trade_cal(start_date, end_date)
        if cal is None or cal.empty or "is_open" not in cal.columns:
            raise DataUnavailable("trade_calendar", "trade_cal empty/invalid")
        self.warehouse.upsert_df("trade_cal", cal[["cal_date", "is_open"]], ("cal_date",))
        open_dates = sorted(
            str(d) for d in cal.loc[pd.to_numeric(cal["is_open"], errors="coerce").fillna(0) == 1, "cal_date"]
            if str(d) <= str(end_date)
        )
        if limit:
            open_dates = open_dates[:limit]
        done = skipped = 0
        errors = []
        for date in open_dates:
            if (not force and all(self.warehouse.has(t, "trade_date", date)
                                  for t in ("breadth", "daily", "daily_basic"))):
                skipped += 1
                continue
            try:
                daily = self.daily_by_date(date, force=force)
                ratio = breadth_from_daily(daily)
                if ratio is None:
                    raise DataUnavailable("breadth", f"daily breadth unavailable for {date}")
                # 先落各数据集，再写 breadth 完成标记；中途失败时下次可重试
                self.batch_ingest_daily(date, force=force)
                self.warehouse.upsert_df(
                    "breadth",
                    pd.DataFrame([{
                        "trade_date": date,
                        "up_ratio": ratio,
                        "coverage": int(len(daily)),
                        "source": "daily",
                        "as_of": date,
                    }]),
                    ("trade_date",),
                )
                done += 1
            except Exception as exc:  # noqa: BLE001
                # 单日失败不阻断整段；记录分段错误，便于续跑
                errors.append({"trade_date": date, "error": str(exc)[:300]})
        return {
            "done": done, "skipped": skipped, "total": len(open_dates), "errors": errors,
        }
