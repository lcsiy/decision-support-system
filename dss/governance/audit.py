"""决策审计日志（JSONL）与规则重放。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class DecisionRecord:
    trade_date: str
    action: str
    ts_code: str = ""
    rule_version: str = ""
    data_as_of: str = ""
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Dict[str, Any] = field(default_factory=dict)
    llm: Dict[str, Any] = field(default_factory=dict)
    data_status: Dict[str, Any] = field(default_factory=dict)
    decision_id: str = ""
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "trade_date": self.trade_date,
            "ts_code": self.ts_code,
            "action": self.action,
            "rule_version": self.rule_version,
            "data_as_of": self.data_as_of,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "llm": self.llm,
            "data_status": self.data_status,
            "created_at": self.created_at,
        }


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, record: DecisionRecord) -> str:
        if not record.decision_id:
            record.decision_id = f"dec-{uuid.uuid4().hex[:16]}"
        if not record.created_at:
            record.created_at = _now()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
        return record.decision_id

    def read_all(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    def get(self, decision_id: str) -> Optional[Dict[str, Any]]:
        for row in self.read_all():
            if row.get("decision_id") == decision_id:
                return row
        return None

    def replay(self, decision_id: str, rule_fn: Callable[[Dict[str, Any]], str]) -> Dict[str, Any]:
        row = self.get(decision_id)
        if row is None:
            raise ValueError(f"决策不存在: {decision_id}")
        actual = rule_fn(row.get("inputs", {}))
        expected = row.get("action")
        return {
            "decision_id": decision_id,
            "expected": expected,
            "actual": actual,
            "match": str(actual) == str(expected),
        }

    def record_human_action(
        self, actor: str, action: str, target: str, reason: str, allowed: bool,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        payload = {
            "event": "human_action",
            "ts": _now(),
            "actor": actor,
            "action": action,
            "target": target,
            "reason": reason,
            "allowed": allowed,
            "context": context or {},
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
