"""将历史截面送入日常决策入口。所有成交只写独立的临时账本。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd

from dss.analysis_engine.features import row_to_features
from dss.domain.models import MarketSnapshot
from dss.kernel.registry import StrategyRegistry
from dss.ledger.fees import FeeModel


@dataclass(frozen=True)
class Replay:
    registry: Optional[StrategyRegistry] = None
    max_positions: int = 3
    observe_pause: bool = False
    manifest_path: Optional[Path] = None
    historical_fees: bool = False
    sticky_pause: bool = False


def historical_a_share_fees(day: str) -> FeeModel:
    """2020 年以来的沪深 A 股。佣金和滑点保持项目假设。"""
    if day < "20200101":
        raise ValueError("尚未配置 2020 年以前的费率")
    return FeeModel(stamp_duty_rate=0.001 if day < "20230828" else 0.0005,
                    transfer_fee_rate=0.00002 if day < "20220429" else 0.00001)


class PanelFeed:
    def __init__(self, panel, states, sectors=None, returns=None):
        self.panel = panel
        self.states = states
        self.dates = sorted(states)
        if set(panel["trade_date"].astype(str)) != set(states):
            raise ValueError("缺少历史交易日环境数据")
        self.sectors = sectors or {}
        self.returns = returns if returns is not None else panel.pivot_table(
            index="trade_date", columns="ts_code", values="pct_chg")
        self.current = None

    def sessions(self, date):
        return [d for d in self.dates if d <= date]

    def sector_map(self):
        return self.sectors

    def correlations(self, date, codes):
        hist = self.returns.loc[self.returns.index < date].tail(60).reindex(columns=codes)
        corr = hist.corr(min_periods=20)
        return {f"{a}|{b}": float(corr.at[a, b]) for i, a in enumerate(codes)
                for b in codes[i+1:] if pd.notna(corr.at[a, b])}

    def snapshot(self, date, as_of):
        if self.current is None or self.current.trade_date != date:
            raise ValueError("回放日期与当前截面不一致")
        return self.current

    def __iter__(self):
        for date, day in self.panel.groupby("trade_date", sort=True):
            features = {row["ts_code"]: row_to_features(row) for row in day.to_dict("records")}
            self.current = MarketSnapshot(
                as_of=str(date), trade_date=str(date), source="warehouse_replay", adjustment="reference_link",
                is_intraday=False, features=features, index_state=self.states[str(date)],
            )
            yield str(date)


def replay_day(feed, directory, initial, replay, fees=None):
    from dss.platform_cli import run_platform_daily

    if replay.historical_fees:
        if fees is not None:
            raise ValueError("按日期回放费率时不可再传入固定费率")
        fees = historical_a_share_fees(feed.current.trade_date)
    return run_platform_daily(
        trade_date=feed.current.trade_date, mode="paper", sync=False, market_data=feed,
        db_path=Path(directory) / "ledger.db", report_dir=directory, initial_equity=initial,
        fee_model=fees, replay=replay, manifest_path=replay.manifest_path,
    )
