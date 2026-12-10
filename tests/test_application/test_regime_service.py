import numpy as np
import pandas as pd
import pytest

from dss.application.regime_service import (
    build_regime_snapshot,
    load_breadth_series,
    policy_for_metadata,
)
from dss.data_layer.data_status import DataUnavailable
from dss.data_layer.warehouse import Warehouse
from dss.domain.models import Horizon, StrategyMetadata
from dataclasses import replace

from dss.domain.regime import (
    MediumTermRegimePolicy,
    MomentumRegimePolicy,
    OversoldRegimePolicy,
    replay,
)

AS_OF = "20261127"


def index_df(days=140):
    dates = pd.date_range(end="2026-11-27", periods=days, freq="B").strftime("%Y%m%d")
    close = np.linspace(4200, 3599, days) - np.sin(np.arange(days)) * 4
    return pd.DataFrame({"trade_date": dates, "close": close})


def snapshot(breadth_today=0.965, series=None):
    return build_regime_snapshot(
        index_df(), series if series is not None else [0.35] * 30,
        breadth_today, as_of=AS_OF,
    )


def test_1127_type_downtrend_with_965_breadth_allows_only_quarter_rebound():
    snap = snapshot(0.965)
    assert snap.base_regime == "downtrend"
    assert snap.breadth_today == pytest.approx(0.965)
    decision = MomentumRegimePolicy().evaluate(snap)
    assert decision.allow_new is True
    assert decision.label == "rebound-tactical"
    assert decision.exposure_cap == 0.20
    assert decision.size_multiplier == 0.25
    assert "不追高" in "；".join(decision.reasons)


def test_breadth_thrust_allows_half_not_full():
    snap = snapshot(0.9, series=[0.3] * 20 + [0.9] * 10)
    assert snap.base_regime == "downtrend"
    decision = MomentumRegimePolicy().evaluate(snap)
    assert decision.label == "rebound-thrust"
    assert decision.exposure_cap == 0.40
    assert decision.size_multiplier == 0.50
    assert decision.exposure_cap < 0.80


def test_strategic_score_thresholds():
    base = snapshot(0.5)
    policy = MomentumRegimePolicy()
    low = replace(base, base_regime="range", strategic_score=30)
    assert policy.evaluate(low).allow_new is False
    mid = replace(base, base_regime="range", strategic_score=55)
    decision = policy.evaluate(mid)
    assert decision.allow_new is True
    assert decision.exposure_cap == 0.50
    assert decision.size_multiplier == 0.50
    high = replace(base, base_regime="uptrend", strategic_score=80)
    assert policy.evaluate(high).size_multiplier == 1.0


def test_missing_today_breadth_fails_closed():
    snap = build_regime_snapshot(index_df(), [0.35] * 30, None, as_of=AS_OF)
    assert snap.data_complete is False
    decision = MomentumRegimePolicy().evaluate(snap)
    assert decision.allow_new is False
    assert decision.label == "data_blocked"


def test_future_index_rows_rejected():
    df = index_df()
    df.loc[len(df)] = ["20261130", 3600.0]
    with pytest.raises(DataUnavailable):
        build_regime_snapshot(df, [0.35] * 30, 0.5, as_of=AS_OF)


def test_iso_as_of_timestamp_does_not_false_trigger_future_rows():
    df = index_df()
    snap = build_regime_snapshot(df, [0.35] * 30, 0.5, as_of="2026-11-27T14:30:07")
    assert snap.data_complete is True
    assert snap.base_regime == "downtrend"


def test_oversold_policy_differs_from_momentum():
    snap = snapshot(0.35)
    assert snap.base_regime == "downtrend"
    momentum = MomentumRegimePolicy().evaluate(snap)
    oversold = OversoldRegimePolicy().evaluate(snap)
    assert momentum.allow_new is False
    assert oversold.allow_new is True
    assert oversold.size_multiplier == 0.25


def test_medium_term_policy_differs_by_horizon():
    base = snapshot(0.35)
    medium = MediumTermRegimePolicy()
    assert medium.evaluate(replace(base, base_regime="downtrend")).allow_new is False
    assert medium.evaluate(replace(base, base_regime="range")).exposure_cap == 0.30
    assert medium.evaluate(replace(base, base_regime="uptrend")).exposure_cap == 0.60


def test_load_breadth_series_rejects_future_and_short_history(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    rows = [
        {"trade_date": f"2026{month:02d}{day:02d}", "up_ratio": 0.5, "coverage": 5000,
         "source": "daily", "as_of": f"2026{month:02d}{day:02d}"}
        for month in range(1, 3) for day in range(1, 29)
    ]
    rows.append({"trade_date": "20261201", "up_ratio": 0.9, "coverage": 5000,
                 "source": "daily", "as_of": "20261201"})
    wh.upsert_df("breadth", pd.DataFrame(rows), ("trade_date",))
    values = load_breadth_series(wh, "20260228")
    assert len(values) == 56
    assert 0.9 not in values

    short = Warehouse(tmp_path / "short.db")
    short.upsert_df("breadth", pd.DataFrame(rows[:5]), ("trade_date",))
    with pytest.raises(DataUnavailable):
        load_breadth_series(short, "20260228")


def test_policy_required_per_strategy_and_replayable():
    metadata = StrategyMetadata(
        strategy_id="momentum-daily-v1", name="m", horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
    )
    with pytest.raises(ValueError):
        policy_for_metadata(metadata, {"momentum-v1": MomentumRegimePolicy()})

    configured = StrategyMetadata(
        strategy_id="momentum-daily-v1", name="m", horizon=Horizon.SHORT_1_2D,
        capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
        regime_policy={"policy": "momentum-v1"},
    )
    policy = policy_for_metadata(configured, {"momentum-v1": MomentumRegimePolicy()})
    snap = snapshot(0.965)
    assert replay(policy, snap).to_audit() == policy.evaluate(snap).to_audit()
