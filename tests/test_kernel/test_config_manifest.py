import json

import pytest

from dss.domain.models import Horizon, StrategyMetadata
from dss.kernel.config import (
    ConfigSnapshot,
    ManifestError,
    StrategyManifest,
    config_hash,
    diff_configs,
    load_manifests,
    verify_manifest,
)


class Strategy:
    metadata = StrategyMetadata(
        strategy_id="momentum-daily-v1", name="日动量",
        horizon=Horizon.SHORT_1_2D, capital_weight=0.2, max_hold_days=2,
        risk_profile={"risk_per_trade_pct": 0.005},
        universe_policy={"exclude": ["688", "301"]},
    )


def manifest(**overrides):
    base = dict(
        strategy_id="momentum-daily-v1", version="1.0.0",
        class_path="dss.strategies.momentum:MomentumDaily",
        sleeve_id="momentum",
        universe_policy={"exclude": ["688", "301"]},
    )
    base.update(overrides)
    return StrategyManifest(**base)


def test_hash_is_key_order_independent_and_detects_drift():
    a = {"risk": 0.005, "max": 3, "nested": {"b": 2, "a": 1}}
    b = {"nested": {"a": 1, "b": 2}, "max": 3, "risk": 0.005}
    assert config_hash(a) == config_hash(b)
    assert diff_configs(a, b)["drifted"] is False
    c = dict(a, risk=0.01)
    diff = diff_configs(a, c)
    assert diff["drifted"] is True
    assert diff["changed"] == ["risk"]


def test_config_snapshot_records_digest():
    snap = ConfigSnapshot({"a": 1})
    assert snap.digest == config_hash({"a": 1})
    assert snap.to_dict()["digest"] == snap.digest


def test_manifest_validation_and_verify():
    m = manifest()
    verify_manifest(Strategy(), m)
    with pytest.raises(ManifestError):
        manifest(version="1.0.0 beta")
    with pytest.raises(ManifestError):
        manifest(class_path="NoModule")
    with pytest.raises(ManifestError):
        manifest(frequency="weekly")
    with pytest.raises(ManifestError):
        verify_manifest(Strategy(), manifest(version="2.0.0"))
    with pytest.raises(ManifestError):
        verify_manifest(Strategy(), manifest(universe_policy={"exclude": ["688"]}))


def test_manifest_config_digest_detects_drift():
    a = manifest(config={"min_edge_ratio": 2.0})
    b = manifest(config={"min_edge_ratio": 2.5})
    assert a.config_digest != b.config_digest
    assert manifest(config={"min_edge_ratio": 2.0}).config_digest == a.config_digest


def test_load_manifests_and_duplicate_ids(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"strategies": [
        manifest().to_dict(),
        manifest(strategy_id="trend-pullback-v1").to_dict(),
    ]}), encoding="utf-8")
    loaded = load_manifests(path)
    assert [m.strategy_id for m in loaded] == ["momentum-daily-v1", "trend-pullback-v1"]

    path.write_text(json.dumps([manifest().to_dict(), manifest().to_dict()]), encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifests(path)
