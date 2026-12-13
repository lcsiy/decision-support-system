"""10 万元组合的整手、净成本、短线退出和跨市场状态测试。"""
import json
from dataclasses import replace

import pytest

from dss.application.session import capital_sleeves
from dss.application.use_cases import AllocateCapital, SignalBatch
from dss.domain.models import Position, Signal, SignalAction
from dss.domain.regime import RotationRegimePolicy
from dss.ledger.fees import FeeModel
from dss.platform_cli import DEFAULT_MANIFEST_PATH, load_strategy_registry
from dss.strategies.short_rotation import AdaptiveQuietRotation, AdaptivePullbackRotation
from tests.test_application.test_platform_cli import _feature, _make_snapshots


OLD = DEFAULT_MANIFEST_PATH.with_name("strategies_short_v1.json")


def allocation(price, fees, cash=100000):
    registry, _, _ = load_strategy_registry(OLD)
    ids = {s.metadata.strategy_id: s.metadata.strategy_id for s in registry.enabled()}
    sid = "adaptive-quiet-v1"
    state = dict(equity=100000, cash=cash, positions=[], prices={})
    if fees:
        state.update(round_trip_pct=fees.round_trip_pct,
                     buy_cost=lambda p, n: fees.calculate(p, n, "buy")["total_fees"])
    alloc = AllocateCapital(registry, sleeves=capital_sleeves(registry, ids, state, .1, 3))
    snap = replace(_make_snapshots()["20261207"], features={"000001.SZ": _feature(price)})
    signal = Signal(sid, "000001.SZ", SignalAction.BUY, snap.as_of, .5, price, price*.96, sleeve_id=sid)
    return alloc.run(SignalBatch(snap.trade_date, snap, [signal]), state)


def test_sizing_uses_account_risk_then_checks_real_round_trip():
    fees = FeeModel()
    assert fees.round_trip_pct(10, 100) == pytest.approx(1.152)
    assert fees.round_trip_pct(10, 800) == pytest.approx(.277)
    assert allocation(10, fees).intents[0].qty == 800
    assert allocation(10, fees, cash=18000).intents[0].qty == 700
    # 50 元只能买一手，不能为摊薄手续费突破止损预算。
    assert allocation(50, fees).rejections[0].reason.startswith("round_trip_cost:")
    assert allocation(10, FeeModel(min_commission=10)).rejections[0].reason.startswith("round_trip_cost:")
    assert allocation(10, None).rejections[0].reason == "missing_fee_model"


def test_weak_market_diverts_only_one_strategy_to_large_low_volatility():
    base = _make_snapshots()["20261207"]
    small = _feature(8, total_mv=100000, amount_ma20=3e7, vol_ratio=.8, ret_20d=-1)
    large = _feature(10, total_mv=1000000, vol_ratio=1, ret_20d=4, atr14=.1)
    snap = replace(base, features={"000001.SZ": small, "000002.SZ": large})
    assert AdaptivePullbackRotation().generate_signals(snap, {})[0].ts_code == "000001.SZ"
    weak = replace(snap, index_state={**snap.index_state, "index_ret_20d": -3})
    assert not AdaptivePullbackRotation().generate_signals(weak, {})
    strategy = AdaptiveQuietRotation()
    pick = strategy.generate_signals(weak, {})[0]
    assert pick.ts_code == "000002.SZ" and pick.evidence["defensive"]
    assert strategy.generate_signals(weak, {}) == []
    weak_small = replace(snap, features={c: dict(f, ret_20d=-6) for c, f in snap.features.items()})
    assert not AdaptivePullbackRotation().generate_signals(weak_small, {})
    assert not AdaptiveQuietRotation().generate_signals(replace(snap, index_state={}), {})


@pytest.mark.parametrize("days,price,reason", [(0, 9, "T+1"), (1, 9.6, "STOP_LOSS"),
                                                (2, 10.6, "TARGET"), (4, 10, "HOLD"), (5, 10, "TIME_STOP")])
def test_exit_rule(days, price, reason):
    strategy = AdaptiveQuietRotation()
    sid = strategy.metadata.strategy_id
    pos = Position("p", sid, sid, "000001.SZ", 100, 10, "20261207", 9.6)
    snap = replace(_make_snapshots()["20261207"], trade_date="20261208" if days else "20261207",
                   features={pos.ts_code: {"close": price}}, index_state={"trading_days_map": {"p": days}})
    assert strategy.review_position(pos, snap).reason == reason


def test_strategy_config_limits(tmp_path):
    path = tmp_path / "bad.json"
    manifest = json.loads(OLD.read_text())
    cfg = manifest["strategies"][0]["config"]
    for k, val in [("max_round_trip_pct", 0), ("risk_per_trade_pct", .006)]:
        old = cfg[k]
        cfg[k] = val
        path.write_text(json.dumps(manifest))
        with pytest.raises(ValueError):
            load_strategy_registry(path)
        cfg[k] = old


def test_rotation_market_stress_blocks_entries():
    from types import SimpleNamespace
    snap = SimpleNamespace(data_complete=True, base_regime="downtrend", index_change_pct=-1, breadth_today=.35)
    policy = RotationRegimePolicy()
    assert policy.evaluate(snap).exposure_cap == .55
    snap.breadth_today = .09
    assert not policy.evaluate(snap).allow_new


def test_comparison_isolates_sizing_selection_and_daily_registry(tmp_path):
    from scripts.compare_short_term import scenarios
    from scripts.run_strategy_backtest import strategy_by_name

    options = scenarios(tmp_path)
    assert all(o.observe_pause for o in options.values())
    registrations = {name: load_strategy_registry(opts.manifest_path)[0] for name, opts in options.items()}
    enabled = {name: {s.metadata.strategy_id for s in reg.enabled()} for name, reg in registrations.items()}
    assert enabled["p0"] == enabled["sizing"] and len(enabled["p0"]) == 4
    assert enabled["single"] == {"adaptive-quiet-v1"}
    assert enabled["combined"] == enabled["single"] | {"reversal-lowliq-v1"}
    assert enabled["adaptive"] == enabled["single"] | {"adaptive-pullback-v1"}
    assert enabled["frozen"] == {"quiet-rotation-v1", "pullback-rotation-v1"}
    assert all("max_round_trip_pct" not in s.metadata.risk_profile for s in registrations["p0"].enabled())
    for s in registrations["combined"].enabled():
        assert strategy_by_name(s.metadata.strategy_id).metadata == s.metadata
        assert s.metadata.risk_profile["max_round_trip_pct"] == .30
    assert load_strategy_registry(OLD)[2] == load_strategy_registry(options["combined"].manifest_path)[2]


def test_daily_short_term_sleeves_and_prices(tmp_path):
    from dss.platform_cli import run_platform_daily
    from tests.test_application.test_platform_cli import _FakeMarketData
    days = _make_snapshots()
    result = run_platform_daily(
        trade_date="20261207", mode="paper", db_path=tmp_path / "isolated.db",
        report_dir=tmp_path, market_data=_FakeMarketData(days), initial_equity=100000, manifest_path=OLD,
    )
    assert result["sleeve_budgets"] == {"adaptive-quiet-v1": 45000, "reversal-lowliq": 18000}
    assert not result["risk_observation_only"]
    assert result["buys"]
    for buy in result["buys"]:
        assert buy["price"] == days["20261207"].features[buy["ts_code"]]["close"]
        assert buy["round_trip_pct"] <= .30
