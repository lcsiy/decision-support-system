"""交易运行模式与 kill switch。

安全原则：
- 默认 ``TRADING_MODE=off``：只出报告，不写池、不下单。
- ``shadow``：规则照跑，但不产生订单（影子模式）。
- ``paper``：模拟成交。
- ``live``：真实下单（仍需通过风控与仓位检查）。
- kill switch 文件存在且 ``active=true`` 时，一律禁止自动下单；
  文件损坏时 fail-closed（按 active 处理），避免“读不到就当没触发”。
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from dss.config import Config

VALID_MODES = ("off", "shadow", "paper", "live")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


class TradingGuard:
    """集中判断“能不能开新仓 / 能不能下单”，并维护 kill switch。"""

    def __init__(
        self,
        mode: Optional[str] = None,
        kill_switch_path: Optional[Path] = None,
        audit_path: Optional[Path] = None,
    ) -> None:
        raw_mode = mode if mode is not None else Config.TRADING_MODE
        self.mode = (raw_mode or "off").strip().lower()
        if self.mode not in VALID_MODES:
            raise ValueError(f"TRADING_MODE 必须是 {VALID_MODES}，当前: {self.mode!r}")

        self.kill_switch_path = Path(kill_switch_path or Config.KILL_SWITCH_FILE)
        self.audit_path = Path(audit_path or (Config.AUDIT_DIR / "control_audit.jsonl"))

    # ------------------------------------------------------------------
    # kill switch
    # ------------------------------------------------------------------
    def kill_switch_status(self) -> Dict[str, Any]:
        """读取 kill switch。文件不存在=未触发；损坏=按触发处理（fail-closed）。"""
        if not self.kill_switch_path.exists():
            return {"active": False, "reason": "", "actor": "", "ts": "", "fail_closed": False}
        try:
            data = json.loads(self.kill_switch_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 故意 fail-closed
            return {
                "active": True,
                "reason": f"kill switch 文件不可读: {exc}",
                "actor": "system",
                "ts": _now(),
                "fail_closed": True,
            }
        return {
            "active": bool(data.get("active", True)),
            "reason": str(data.get("reason", "")),
            "actor": str(data.get("actor", "")),
            "ts": str(data.get("ts", "")),
            "fail_closed": False,
        }

    def kill_switch_active(self) -> bool:
        return bool(self.kill_switch_status()["active"])

    # ------------------------------------------------------------------
    # 权限
    # ------------------------------------------------------------------
    def allow_new_positions(self) -> bool:
        """是否允许新开仓。off/shadow/未授权模式一律不允许。"""
        return self.mode in ("paper", "live") and not self.kill_switch_active()

    def allow_orders(self) -> bool:
        """是否允许自动下单（含卖出）。kill switch 触发时一律不允许自动下单。"""
        return self.allow_new_positions()

    def allow_manual_risk_reduction(self) -> bool:
        """人工减仓/卖出始终允许（降低风险），但会被审计。"""
        return not self.kill_switch_active()

    def snapshot(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "allow_new_positions": self.allow_new_positions(),
            "allow_orders": self.allow_orders(),
            "kill_switch": self.kill_switch_status(),
        }

    # ------------------------------------------------------------------
    # 状态变更
    # ------------------------------------------------------------------
    def activate_kill_switch(self, reason: str, actor: str = "cli") -> Dict[str, Any]:
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("启用 kill switch 必须给出原因")
        payload = {"active": True, "reason": reason, "actor": actor, "ts": _now()}
        _atomic_write_json(self.kill_switch_path, payload)
        self._audit("kill_switch_on", actor=actor, reason=reason)
        return payload

    def deactivate_kill_switch(self, reason: str, actor: str = "cli") -> Dict[str, Any]:
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("关闭 kill switch 必须给出原因")
        payload = {"active": False, "reason": reason, "actor": actor, "ts": _now()}
        _atomic_write_json(self.kill_switch_path, payload)
        self._audit("kill_switch_off", actor=actor, reason=reason)
        return payload

    # ------------------------------------------------------------------
    # 审计
    # ------------------------------------------------------------------
    def _audit(self, event: str, actor: str, reason: str, extra: Optional[Dict[str, Any]] = None) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": _now(),
            "event": event,
            "actor": actor,
            "reason": reason,
            "mode": self.mode,
        }
        if extra:
            record.update(extra)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dss.controls.trading_guard",
        description="DSS 运行模式与 kill switch 控制",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="查看当前模式与 kill switch")
    group.add_argument("--on", metavar="REASON", help="启用 kill switch")
    group.add_argument("--off", metavar="REASON", help="关闭 kill switch")
    parser.add_argument("--actor", default="cli", help="操作人/来源")
    args = parser.parse_args(argv)

    guard = TradingGuard()
    if args.status:
        print(json.dumps(guard.snapshot(), ensure_ascii=False, indent=2))
    elif args.on:
        guard.activate_kill_switch(args.on, actor=args.actor)
        print(json.dumps(guard.snapshot(), ensure_ascii=False, indent=2))
    elif args.off:
        guard.deactivate_kill_switch(args.off, actor=args.actor)
        print(json.dumps(guard.snapshot(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
