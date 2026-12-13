"""运行身份只依赖可复现的执行输入，日常模拟与相同规则的回放可按此匹配。"""
from dataclasses import asdict
from functools import lru_cache
import hashlib
from pathlib import Path

from dss.kernel.config import config_hash

ROOT = Path(__file__).resolve().parents[2]


def execution_file(path: Path) -> bool:
    """验证触发条件和版本指纹共用同一组路径，含新增和删除的交易模块。"""
    if path.parts[:1] != ("dss",) or path.suffix != ".py":
        return False
    if path.parts[1] in {"performance", "backtest"}:
        return path.name in {"metrics.py", "replay.py", "prepare.py", "broker.py"}
    return path.parts[1] not in {"governance", "ops", "llm_analyst", "optimization_engine",
                                 "interface_layer", "decision_core", "swing_cli.py"}


@lru_cache(maxsize=512)
def _digest(path, mtime_ns, size):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_id(root=ROOT):
    hashes = {}
    for path in (root/"dss").rglob("*.py"):
        relative = path.relative_to(root)
        if execution_file(relative):
            stat = path.stat()
            hashes[relative.as_posix()] = _digest(path, stat.st_mtime_ns, stat.st_size)
    return config_hash(hashes)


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
    return config_hash(data), data
