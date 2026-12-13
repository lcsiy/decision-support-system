"""主动短线方案必须显式启用，历史回放和日常定仓共用规则。"""
from dataclasses import replace
import json

import pytest

from dss.backtest.replay import historical_a_share_fees
from dss.kernel.strategy_config import allocation_profile
from dss.platform_cli import DEFAULT_MANIFEST_PATH, load_strategy_registry, run_platform_daily
from dss.strategies.short_rotation import GuardedQuiet, GuardedSize
from tests.test_application.test_platform_cli import _feature, _make_snapshots, _FakeMarketData

ACTIVE = DEFAULT_MANIFEST_PATH.with_name("strategies_active.json")
OLD = DEFAULT_MANIFEST_PATH.with_name("strategies_short_v1.json")


def test_new_profile_is_explicit_and_cannot_mix_limits(tmp_path):
    old = allocation_profile(load_strategy_registry(OLD)[0])
    new = allocation_profile(load_strategy_registry(ACTIVE)[0])
    assert (old.trade_risk, old.heat, old.gross, old.cash_buffer) == (.005, .025, .8, .1)
    assert (new.trade_risk, new.heat, new.gross, new.cash_buffer) == (.008, .04, 1, 0)
    path = tmp_path / "bad.json"
    for key, value in (("allocation", "standard"), ("allocation", "invalid"),
                       ("capital_weight", 0), ("capital_weight", .6), ("risk_per_trade_pct", .009)):
        spec = json.loads(ACTIVE.read_text())
        spec["strategies"][0]["config"][key] = value
        path.write_text(json.dumps(spec))
        with pytest.raises(ValueError):
            load_strategy_registry(path)


def sample(week):
    base = _make_snapshots()["20261207"]
    return replace(base, features={
        "000001.SZ": _feature(10, total_mv=100000, amount_ma20=3e7, vol_ratio=1, ret_20d=-7, ret_5d=week),
        "000002.SZ": _feature(20, total_mv=500000, atr14=.15, vol_ratio=.8, ret_20d=-5, ret_5d=week),
    })


@pytest.mark.parametrize("week", [-2, None, float("nan")])
def test_style_guard_controls_both_sleeves(week):
    snap = sample(week)
    signal = GuardedQuiet().generate_signals(snap, {})[0]
    assert signal.evidence["defensive"] and signal.ts_code == "000002.SZ"
    assert not GuardedSize().generate_signals(snap, {})
    rebound = sample(1)
    assert not GuardedQuiet().generate_signals(rebound, {})[0].evidence["defensive"]
    assert GuardedSize().generate_signals(rebound, {})[0].ts_code == "000001.SZ"


def test_active_account_sizes_by_equity_and_keeps_stop(tmp_path):
    snap = sample(1)
    day = snap.trade_date
    result = run_platform_daily(trade_date=day, mode="paper", db_path=tmp_path / "paper.db",
                                report_dir=tmp_path, manifest_path=ACTIVE, initial_equity=100000,
                                market_data=_FakeMarketData({day: snap}))
    assert not result["risk_observation_only"]
    assert result["sleeve_budgets"] == {"guarded-quiet-v1": 50000, "guarded-size-v1": 50000}
    assert result["buys"]
    for b in result["buys"]:
        assert 18000 <= b["qty"] * b["price"] <= 20000
        assert b["qty"] * (b["price"] - b["stop_price"]) <= 800.001
        assert b["round_trip_pct"] <= .30
    assert result["account"]["cash"] >= 0


def test_cost_schedule_and_replay_variants(tmp_path):
    from scripts.compare_active_short import scenarios

    assert historical_a_share_fees("20220428").transfer_fee_rate == .00002
    assert historical_a_share_fees("20220429").transfer_fee_rate == .00001
    assert historical_a_share_fees("20230827").stamp_duty_rate == .001
    assert historical_a_share_fees("20230828").stamp_duty_rate == .0005
    assert historical_a_share_fees("20210104").calculate(10, 100, "buy")["stamp_duty"] == 0
    with pytest.raises(ValueError):
        historical_a_share_fees("20191231")
    groups = scenarios(tmp_path)
    assert groups["new_tax"].historical_fees and not groups["new"].historical_fees
    assert not groups["new_pause"].observe_pause and groups["new"].observe_pause
    for name, source in (("old", OLD), ("new", ACTIVE)):
        assert load_strategy_registry(groups[name].manifest_path)[2] == load_strategy_registry(source)[2]
    sized = load_strategy_registry(groups["sized"].manifest_path)[0]
    assert [s.metadata.capital_weight for s in sized.enabled()] == [.7, .3]


def test_switch_daily_sizing_and_style(tmp_path):
    from scripts.run_strategy_backtest import strategy_by_name
    from scripts.compare_active_short import scenarios

    strategy = strategy_by_name("size-switch-v1")
    assert strategy.generate_signals(sample(-1), {})[0].evidence["defensive"]
    normal = sample(1)
    result = run_platform_daily(trade_date=normal.trade_date, mode="paper", db_path=tmp_path / "sim.db",
                                report_dir=tmp_path, initial_equity=100000,
                                market_data=_FakeMarketData({normal.trade_date: normal}))
    assert result["sleeve_budgets"] == {"size-switch-v1": 100000}
    assert len(result["buys"]) == 1
    buy = result["buys"][0]
    assert buy["ts_code"] == "000001.SZ" and 19000 <= buy["qty"] * buy["price"] <= 20000
    opts = scenarios(tmp_path)
    assert load_strategy_registry(opts["switch"].manifest_path)[2] == load_strategy_registry()[2]
    assert all(load_strategy_registry(v.manifest_path)[0].enabled() for v in opts.values())
