"""分层 kill switch：账户 / sleeve / 标的。

halt：禁止一切新订单；reduce_only：只允许卖出（降低风险）。
触发与恢复都必须给出原因；账户级恢复只能人工 reset。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Tuple

from dss.domain.models import OrderIntent


class KillScope(str, Enum):
    ACCOUNT = "account"
    SLEEVE = "sleeve"
    INSTRUMENT = "instrument"


class KillMode(str, Enum):
    HALT = "halt"
    REDUCE_ONLY = "reduce_only"


@dataclass(frozen=True)
class KillEvent:
    scope: KillScope
    target: str
    mode: KillMode
    reason: str
    actor: str
    at: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "scope": self.scope.value, "target": self.target, "mode": self.mode.value,
            "reason": self.reason, "actor": self.actor, "at": self.at,
        }


@dataclass
class KillSwitchRegistry:
    events: List[KillEvent] = field(default_factory=list)
    history: List[KillEvent] = field(default_factory=list)

    def trigger(
        self,
        scope: KillScope,
        target: str,
        mode: KillMode,
        reason: str,
        actor: str = "system",
    ) -> KillEvent:
        if not (reason or "").strip():
            raise ValueError("触发 kill switch 必须给出原因")
        event = KillEvent(
            scope=scope, target=str(target), mode=mode, reason=reason.strip(),
            actor=actor, at=datetime.now().isoformat(timespec="seconds"),
        )
        self.events.append(event)
        self.history.append(event)
        return event

    def reset(self, scope: KillScope, target: str, reason: str, actor: str = "human") -> None:
        if not (reason or "").strip():
            raise ValueError("恢复 kill switch 必须给出原因")
        if scope == KillScope.ACCOUNT and actor != "human":
            raise ValueError("账户级 kill switch 只能人工恢复")
        self.events = [
            e for e in self.events
            if not (e.scope == scope and e.target == str(target))
        ]
        self.history.append(KillEvent(
            scope=scope, target=str(target), mode=KillMode.HALT,
            reason=f"RESET: {reason.strip()}", actor=actor,
            at=datetime.now().isoformat(timespec="seconds"),
        ))

    def allows(self, intent: OrderIntent) -> Tuple[bool, str]:
        for event in self.events:
            if event.scope == KillScope.ACCOUNT:
                if event.mode == KillMode.HALT:
                    return False, "ACCOUNT_HALT"
                if event.mode == KillMode.REDUCE_ONLY and intent.side == "buy":
                    return False, "ACCOUNT_REDUCE_ONLY"
            elif event.scope == KillScope.SLEEVE and event.target == intent.sleeve_id:
                if event.mode == KillMode.HALT:
                    return False, f"SLEEVE_HALT:{intent.sleeve_id}"
                if event.mode == KillMode.REDUCE_ONLY and intent.side == "buy":
                    return False, f"SLEEVE_REDUCE_ONLY:{intent.sleeve_id}"
            elif event.scope == KillScope.INSTRUMENT and event.target == intent.ts_code:
                if intent.side == "buy":
                    return False, f"INSTRUMENT_BLOCKED:{intent.ts_code}"
        return True, ""
