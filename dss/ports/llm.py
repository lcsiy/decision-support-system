from __future__ import annotations

from typing import Any, Dict, Protocol, runtime_checkable


@runtime_checkable
class LLMPort(Protocol):
    def annotate(self, context: Dict[str, Any]) -> Dict[str, Any]:
        ...
