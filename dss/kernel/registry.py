from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from dss.domain.models import StrategyMetadata
from dss.ports.strategy import Strategy


class StrategyRegistry:
    def __init__(self):
        self._strategies: Dict[str, Strategy] = {}
        self._enabled: Dict[str, bool] = {}

    def register(self, strategy: Strategy, enabled: bool = True) -> None:
        metadata = getattr(strategy, "metadata", None)
        if not isinstance(metadata, StrategyMetadata):
            raise ValueError("策略缺少合法 StrategyMetadata")
        sid = metadata.strategy_id
        if sid in self._strategies:
            existing = self._strategies[sid].metadata.version
            if existing == metadata.version:
                raise ValueError(f"策略已注册且版本相同: {sid}@{existing}")
        self._strategies[sid] = strategy
        self._enabled[sid] = bool(enabled)

    def register_from_manifest(self, strategy: Strategy, manifest: Any) -> None:
        """按 manifest 的 enabled 注册；用于 v1/v2 并存时默认禁用 v1。"""
        if manifest.strategy_id != getattr(strategy.metadata, "strategy_id", None):
            raise ValueError("manifest 与策略 strategy_id 不一致")
        self.register(strategy, enabled=bool(manifest.enabled))

    def get(self, strategy_id: str) -> Strategy:
        if strategy_id not in self._strategies:
            raise KeyError(f"未注册策略: {strategy_id}")
        return self._strategies[strategy_id]

    def enable(self, strategy_id: str) -> None:
        self.get(strategy_id)
        self._enabled[strategy_id] = True

    def disable(self, strategy_id: str) -> None:
        self.get(strategy_id)
        self._enabled[strategy_id] = False

    def enabled(self) -> List[Strategy]:
        return [
            strategy for sid, strategy in self._strategies.items()
            if self._enabled.get(sid, False)
        ]

    def is_enabled(self, strategy_id: str) -> bool:
        return bool(self._enabled.get(strategy_id, False))

    def all(self) -> List[Strategy]:
        return list(self._strategies.values())

    def validate_manifests(
        self,
        manifests: Sequence[Any],
        global_config: Optional[Any] = None,
    ) -> List[Any]:
        """启动校验：manifest 与已注册策略一致、风险不超全局上限。"""
        from dss.kernel.config import verify_manifest
        from dss.kernel.strategy_config import (
            GlobalRiskConfig,
            allocation_profile,
            resolve_strategy_config,
            validate_portfolio_config,
        )

        cfg = global_config or GlobalRiskConfig(max_risk_per_trade_pct=allocation_profile(self).trade_risk)
        effective = []
        for manifest in manifests:
            if not getattr(manifest, "enabled", True):
                continue
            strategy = self.get(manifest.strategy_id)
            verify_manifest(strategy, manifest)
            effective.append(resolve_strategy_config(strategy.metadata, cfg))
        validate_portfolio_config(effective, cfg)
        return effective
