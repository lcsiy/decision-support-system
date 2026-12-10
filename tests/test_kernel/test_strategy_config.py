import pytest

from dss.domain.models import Horizon, StrategyMetadata
from dss.kernel.config import StrategyManifest
from dss.kernel.registry import StrategyRegistry
from dss.kernel.strategy_config import (
    GlobalRiskConfig,
    StrategyConfigError,
    resolve_strategy_config,
    validate_portfolio_config,
)


def metadata(sid="momentum-daily-v1", risk=0.005, weight=0.2, hold=2):
    return StrategyMetadata(
        strategy_id=sid, name=sid, horizon=Horizon.SHORT_1_2D,
        capital_weight=weight, max_hold_days=hold,
        risk_profile={"risk_per_trade_pct": risk},
    )


class Strategy:
    def __init__(self, meta):
        self.metadata = meta

    def build_universe(self, snapshot, portfolio):
        return []

    def generate_signals(self, snapshot, portfolio):
        return []

    def review_position(self, position, snapshot):
        return None

    def plan_exit(self, position, snapshot):
        return None


def manifest(sid="momentum-daily-v1", version="1.0.0", enabled=True):
    return StrategyManifest(
        strategy_id=sid, version=version,
        class_path="dss.strategies.momentum:MomentumDaily",
        sleeve_id="momentum", enabled=enabled,
    )


def test_risk_over_global_rejected_or_clipped():
    cfg = GlobalRiskConfig(max_risk_per_trade_pct=0.005)
    with pytest.raises(StrategyConfigError):
        resolve_strategy_config(metadata(risk=0.02), cfg)
    clipped = resolve_strategy_config(
        metadata(risk=0.02), GlobalRiskConfig(max_risk_per_trade_pct=0.005, allow_clip=True),
    )
    assert clipped.risk_per_trade_pct == 0.005
    assert clipped.clipped == ("risk_per_trade_pct",)


def test_hold_days_over_global_rejected_or_clipped():
    cfg = GlobalRiskConfig(max_hold_days=2)
    with pytest.raises(StrategyConfigError):
        resolve_strategy_config(metadata(hold=10), cfg)
    clipped = resolve_strategy_config(
        metadata(hold=10), GlobalRiskConfig(max_hold_days=2, allow_clip=True),
    )
    assert clipped.max_hold_days == 2


def test_total_capital_weight_limit():
    a = resolve_strategy_config(metadata("a", weight=0.6), GlobalRiskConfig())
    b = resolve_strategy_config(metadata("b", weight=0.6), GlobalRiskConfig())
    with pytest.raises(StrategyConfigError):
        validate_portfolio_config([a, b], GlobalRiskConfig())


def test_registry_manifest_startup_validation():
    registry = StrategyRegistry()
    registry.register(Strategy(metadata()))
    effective = registry.validate_manifests([manifest()])
    assert effective[0].strategy_id == "momentum-daily-v1"

    with pytest.raises(ValueError):
        registry.validate_manifests([manifest(version="2.0.0")])
    with pytest.raises(KeyError):
        registry.validate_manifests([manifest("unknown")])
    assert registry.validate_manifests([manifest(enabled=False)]) == []
