"""运行身份只依赖可复现的执行输入，日常模拟与相同规则的回放可按此匹配。"""
from dataclasses import asdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from dss.kernel.config import canonical_json, config_hash
from dss.performance.behavior import validation_identity

ROOT = Path(__file__).resolve().parents[2]


def execution_file(path: Path) -> bool:
    """沿用原始交易源码范围，供旧运行记录复核。"""
    if path.parts[:1] != ("dss",) or path.suffix != ".py":
        return False
    if path.parts[1] in {"performance", "backtest"}:
        return path.name in {"metrics.py", "replay.py", "prepare.py", "broker.py"}
    return path.parts[1] not in {"governance", "ops", "llm_analyst", "optimization_engine",
                                 "interface_layer", "decision_core", "swing_cli.py"}


@lru_cache(maxsize=512)
def _digest(path, mtime_ns, size):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_id(root=ROOT, *, full=False):
    hashes = {}
    for path in (root/"dss").rglob("*.py"):
        relative = path.relative_to(root)
        if full or execution_file(relative):
            stat = path.stat()
            hashes[relative.as_posix()] = _digest(path, stat.st_mtime_ns, stat.st_size)
    return config_hash(hashes)


@lru_cache(maxsize=128)
def _validation(encoded):
    return validation_identity(json.loads(encoded))


def identity(manifests, registry, fees, initial, replay):
    policy = ("observe" if replay and replay.observe_pause else
              "sticky" if replay and replay.sticky_pause else "cooldown")
    manifest = [m.to_dict() for m in manifests]
    versions = {s.metadata.strategy_id: s.metadata.version for s in registry.enabled()}
    data = dict(code=source_id(), strategies=manifest, enabled=versions,
                initial=float(initial), fees=asdict(fees), risk=policy,
                historical_fees=bool(replay and replay.historical_fees))
    if replay and replay.registry:
        data["overrides"] = [asdict(s.metadata) for s in registry.enabled()]
        data["max_positions"] = replay.max_positions
    data["software"] = source_id(full=True)
    data["validation"] = _validation(canonical_json(data))
    return config_hash(data), data
