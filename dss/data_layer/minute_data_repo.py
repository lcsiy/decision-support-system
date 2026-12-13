"""分时行情访问层，历史 CSV 只读兼容。"""
from .minute_store import MinuteStore, quote_tuple
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any

import pandas as pd


class MinuteDataRepository:
    """
    分钟数据仓库 — SQLite 快照与旧 CSV 兼容读取。

    使用方式:
        repo = MinuteDataRepository(Path("data/minute_data"))
        df = repo.read("20260103", "600036.SH")
        repo.append_snapshot("20260103", "600036.SH", record_dict)
    """

    def __init__(self, data_dir: Path):
        """
        Args:
            data_dir: 分钟数据存储目录
        """
        self.store = MinuteStore(data_dir)
        self._data_dir = Path(data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)

    # ---- 公共读接口 ----

    def read(self, date_str: str, ts_code: str) -> Optional[pd.DataFrame]:
        """
        读取指定日期和股票的分钟数据。

        Args:
            date_str: 日期字符串 (YYYYMMDD)
            ts_code: 股票代码 (e.g. 600036.SH)

        Returns:
            DataFrame 或 None（文件不存在或读取失败）
        """
        # 仅供盘后研究。盘中严格查询必须经 MinuteStore 的 as_of 接口。
        frame = None
        degraded = None
        if self.store.path.exists():
            try:
                loaded = self.store.series(date_str, ts_code)
                if not loaded.empty:
                    frame = loaded
            except (sqlite3.Error, pd.errors.DatabaseError, ValueError, OSError) as exc:
                degraded = "sqlite_error"
                logging.getLogger(__name__).warning("分钟库读取异常，尝试历史 CSV %s %s", ts_code, exc)
        file_path = self._resolve_path(date_str, ts_code)
        if file_path is None or (frame is not None and frame.source.eq("csv").any()):
            return frame
        try:
            df = pd.read_csv(file_path)
            if "timestamp" not in df and "time" in df:
                df["timestamp"] = pd.to_datetime(date_str + " " + df["time"], format="%Y%m%d %H:%M:%S")
            else:
                df["timestamp"] = pd.to_datetime(df["timestamp"])
            df["source"] = "csv"
            if frame is None:
                if degraded:
                    df.attrs["degraded"] = degraded
                return df
            return (pd.concat([df, frame], ignore_index=True)
                    .drop_duplicates("timestamp", keep="last").sort_values("timestamp").reset_index(drop=True))
        except (ValueError, OSError, KeyError) as exc:
            logging.getLogger(__name__).warning("旧分钟文件读取失败 %s %s", ts_code, exc)
            if frame is not None:
                frame.attrs["degraded"] = "csv_error"
            return frame

    def read_recent_minutes(self, date_str: str, ts_code: str,
                            minutes: int = 30) -> Optional[pd.DataFrame]:
        """
        读取最近 N 分钟的分钟数据。

        Args:
            date_str: 日期字符串
            ts_code: 股票代码
            minutes: 最近 N 分钟

        Returns:
            过滤后的 DataFrame 或 None
        """
        df = self.read(date_str, ts_code)
        if df is None or len(df) < 3:
            return None

        if 'timestamp' in df.columns:
            start_time = datetime.now() - timedelta(minutes=minutes)
            tail = df[(df['timestamp'] >= start_time) & (df['timestamp'] <= datetime.now())]
            if len(tail) >= 3:
                return tail

        return None

    def append_snapshot(self, date_str: str, ts_code: str, record: Dict[str, Any]) -> bool:
        """补录决策时点快照，不把单只股票冒充完整批次。"""
        minute = str(record["timestamp"])[:16]
        if minute[:10].replace("-", "") != date_str:
            raise ValueError("报价日期与交易日期不符")
        slot = minute[11:]
        with self.store.connect(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM minute_quotes WHERE day=? AND slot=? AND code=? AND state='ok'",
                          (date_str, slot, ts_code)).fetchone():
                return False
            from .minute_store import INSERT
            db.execute(INSERT, quote_tuple(date_str, slot, ts_code, record, seq=-1, source="decision"))
        return True

    # ---- 验证白名单 ----

    def load_verification_watchlist(
        self, watchlist_path: Optional[Path] = None
    ) -> List[Dict[str, str]]:
        """
        加载次日验证白名单（来自 feedback_recorder）。

        Args:
            watchlist_path: watchlist JSON 文件路径，None 则自动推断

        Returns:
            需要强制采集的股票列表 [{'ts_code': ..., 'name': ...}, ...]
        """
        if watchlist_path is None:
            # 自动推断路径: data/feedback/verification_watchlist.json
            watchlist_path = self._data_dir.parent / 'feedback' / 'verification_watchlist.json'

        if not watchlist_path.exists():
            return []

        try:
            with open(watchlist_path, 'r', encoding='utf-8') as f:
                watchlist = json.load(f)

            target_date = watchlist.get('target_date', '')
            today = datetime.now().strftime('%Y%m%d')

            if target_date != today:
                return []

            stocks = watchlist.get('stocks', [])
            return [
                {'ts_code': s['ts_code'], 'name': s['name']}
                for s in stocks
            ]
        except Exception:
            return []

    # ---- 文件操作 ----

    def list_files(self, date_str: str) -> List[Path]:
        """列出指定日期的所有分钟数据文件"""
        pattern = f"{date_str}_*.csv"
        return sorted(self._data_dir.glob(pattern))

    def file_exists(self, date_str: str, ts_code: str) -> bool:
        """检查分钟数据文件是否存在"""
        return self.read(date_str, ts_code) is not None

    # ---- 内部方法 ----

    def _file_path(self, date_str: str, ts_code: str) -> Path:
        """构建文件路径"""
        code_safe = ts_code.replace('.', '_')
        return self._data_dir / f"{date_str}_{code_safe}.csv"

    def _resolve_path(self, date_str: str, ts_code: str) -> Optional[Path]:
        """解析文件路径"""
        file_path = self._file_path(date_str, ts_code)
        if file_path.exists():
            return file_path
        return None

    @property
    def data_dir(self) -> Path:
        """数据目录路径"""
        return self._data_dir
