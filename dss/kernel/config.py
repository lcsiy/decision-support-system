"""配置哈希与策略 manifest：启动校验、漂移可审计。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional


class ManifestError(ValueError):
    pass


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        default=str,
    )


def config_hash(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ConfigSnapshot:
    config: Dict[str, Any]
    digest: str = ""
    captured_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def __post_init__(self):
        if not self.digest:
            object.__setattr__(self, "digest", config_hash(self.config))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "digest": self.digest,
            "captured_at": self.captured_at,
            "config": self.config,
        }


def diff_configs(old: Mapping[str, Any], new: Mapping[str, Any]) -> Dict[str, Any]:
    old_hash = config_hash(old)
    new_hash = config_hash(new)
    changed = sorted(
        key for key in set(old) | set(new)
        if old.get(key) != new.get(key)
    )
    return {
        "old_hash": old_hash,
        "new_hash": new_hash,
        "changed": changed,
        "drifted": old_hash != new_hash,
    }


@dataclass(frozen=True)
class StrategyManifest:
    strategy_id: str
    version: str
    class_path: str
    sleeve_id: str
    frequency: str = "daily"
    enabled: bool = True
    config: Dict[str, Any] = field(default_factory=dict)
    universe_policy: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.strategy_id or any(ch.isspace() for ch in self.strategy_id):
            raise ManifestError("strategy_id 不能为空/含空白")
        if not self.version or any(ch.isspace() for ch in self.version):
            raise ManifestError("version 不能为空/含空白")
        if "." not in self.class_path:
            raise ManifestError("class_path 必须是 module.Class")
        if not self.sleeve_id or any(ch.isspace() for ch in self.sleeve_id):
            raise ManifestError("sleeve_id 不能为空/含空白")
        if self.frequency not in ("daily", "intraday"):
            raise ManifestError("frequency 必须是 daily/intraday")
        if not isinstance(self.config, dict) or not isinstance(self.universe_policy, dict):
            raise ManifestError("config/universe_policy 必须是 dict")

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "StrategyManifest":
        required = ("strategy_id", "version", "class_path", "sleeve_id")
        missing = [key for key in required if not payload.get(key)]
        if missing:
            raise ManifestError(f"manifest 缺少字段: {missing}")
        return cls(
            strategy_id=str(payload["strategy_id"]),
            version=str(payload["version"]),
            class_path=str(payload["class_path"]),
            sleeve_id=str(payload["sleeve_id"]),
            frequency=str(payload.get("frequency", "daily")),
            enabled=bool(payload.get("enabled", True)),
            config=dict(payload.get("config", {})),
            universe_policy=dict(payload.get("universe_policy", {})),
        )

    @property
    def config_digest(self) -> str:
        return config_hash({
            "strategy_id": self.strategy_id,
            "version": self.version,
            "sleeve_id": self.sleeve_id,
            "frequency": self.frequency,
            "config": self.config,
            "universe_policy": self.universe_policy,
        })

    def to_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "version": self.version,
            "class_path": self.class_path,
            "sleeve_id": self.sleeve_id,
            "frequency": self.frequency,
            "enabled": self.enabled,
            "config": self.config,
            "universe_policy": self.universe_policy,
            "config_digest": self.config_digest,
        }


def verify_manifest(strategy: Any, manifest: StrategyManifest) -> None:
    metadata = getattr(strategy, "metadata", None)
    if metadata is None:
        raise ManifestError("策略缺少 metadata")
    errors: List[str] = []
    if metadata.strategy_id != manifest.strategy_id:
        errors.append(f"strategy_id 不匹配: {metadata.strategy_id} != {manifest.strategy_id}")
    if metadata.version != manifest.version:
        errors.append(f"version 不匹配: {metadata.version} != {manifest.version}")
    if manifest.universe_policy and metadata.universe_policy != manifest.universe_policy:
        errors.append("universe_policy 与 manifest 不一致")
    if errors:
        raise ManifestError("; ".join(errors))


def load_manifests(path: str | Path) -> List[StrategyManifest]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = raw.get("strategies", raw) if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ManifestError("manifest 文件必须是列表或 {strategies: [...]}")
    manifests = [StrategyManifest.from_dict(entry) for entry in entries]
    ids = [m.strategy_id for m in manifests]
    if len(ids) != len(set(ids)):
        raise ManifestError("manifest 中 strategy_id 重复")
    return manifests
