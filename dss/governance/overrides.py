"""人工干预保护：硬止损不可取消、仓位上限不可被人工提高。"""

from __future__ import annotations

from typing import Any, Dict

HARD_STOP_REASONS = {"STOP_LOSS", "PROFIT_TO_LOSS"}


class OverrideRejected(ValueError):
    pass


def validate_human_override(
    action: str,
    target: str,
    requested: Dict[str, Any],
) -> Dict[str, Any]:
    """返回 {'allowed': True} 或抛 OverrideRejected。"""
    action_lower = str(action).lower()
    requested = requested or {}

    if requested.get("cancel_stop") or action_lower in ("cancel_stop", "disable_stop"):
        raise OverrideRejected("禁止取消硬止损；硬止损只能由规则触发")
    if requested.get("raise_position_cap") or action_lower in ("raise_position_cap", "increase_max_position"):
        raise OverrideRejected("禁止人工提高单票/总仓位上限")
    if str(requested.get("stop_reason", "")).upper() in HARD_STOP_REASONS and action_lower in ("cancel", "override"):
        raise OverrideRejected("禁止覆盖 STOP_LOSS/PROFIT_TO_LOSS 规则")

    return {"allowed": True, "action": action, "target": target}
