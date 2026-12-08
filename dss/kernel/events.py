from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List


@dataclass(frozen=True)
class Event:
    name: str
    payload: Dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class EventBus:
    """进程内同步事件总线（单机足够，不引入 Kafka/Redis）。"""

    def __init__(self):
        self._handlers: Dict[str, List[Callable[[Event], Any]]] = {}

    def subscribe(self, name: str, handler: Callable[[Event], Any]) -> None:
        self._handlers.setdefault(name, []).append(handler)

    def unsubscribe(self, name: str, handler: Callable[[Event], Any]) -> None:
        handlers = self._handlers.get(name, [])
        if handler in handlers:
            handlers.remove(handler)

    def publish(self, event: Event) -> List[Any]:
        results = []
        for handler in list(self._handlers.get(event.name, [])):
            results.append(handler(event))
        return results

    def clear(self) -> None:
        self._handlers.clear()
