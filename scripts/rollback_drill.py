#!/usr/bin/env python3
"""回滚演练：从最近备份恢复到临时目录并校验关键文件 SHA256。"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.ops.backup import restore_backup, sha256_file

KEY_FILES = [
    "data/swing/swing_pool.json",
    "openspec/changes/archive/2026-11-28-rebuild-dss-usable-trading-system/proposal.md",
    "openspec/changes/multi-strategy-trading-platform/tasks.md",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="DSS 回滚演练")
    parser.add_argument("--backup", default=None)
    parser.add_argument("--target", default=None)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    backup = Path(args.backup) if args.backup else sorted(Path(_PROJECT_ROOT / "backups").glob("dss-backup-*"))[-1]
    stamp = datetime.now().strftime("%Y%m%d")
    target = Path(args.target) if args.target else Path(f"/tmp/dss-rollback-drill-{stamp}")
    output = Path(args.output) if args.output else (_PROJECT_ROOT / "docs" / f"rollback-drill-{stamp}.md")

    if target.exists():
        shutil.rmtree(target)
    restore_backup(backup, target)

    checks = []
    for rel in KEY_FILES:
        src = backup / rel
        dst = target / rel
        checks.append({
            "file": rel,
            "source_exists": src.exists(),
            "restored_exists": dst.exists(),
            "hash_match": src.exists() and dst.exists() and sha256_file(src) == sha256_file(dst),
        })

    result = {"backup": str(backup), "target": str(target), "checks": checks}
    print(json.dumps(result, ensure_ascii=False, indent=2))

    ok = all(c["hash_match"] for c in checks)
    lines = [
        f"# 回滚演练 {stamp}",
        "",
        f"- 备份：`{backup}`",
        f"- 恢复目标：`{target}`",
        "",
        "| 文件 | 备份存在 | 恢复存在 | SHA256 一致 |",
        "|---|---:|---:|---:|",
    ]
    for c in checks:
        lines.append(
            f"| `{c['file']}` | {'✅' if c['source_exists'] else '❌'} | "
            f"{'✅' if c['restored_exists'] else '❌'} | {'✅' if c['hash_match'] else '❌'} |"
        )
    lines += ["", "## 结论", "", "恢复流程可执行，关键文件校验和一致。" if ok else "存在不一致，需排查备份/恢复流程。"]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"WROTE {output}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
