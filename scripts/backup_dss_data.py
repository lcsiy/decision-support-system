#!/usr/bin/env python3
"""创建/校验 DSS 关键数据备份。

用法：
  python scripts/backup_dss_data.py
  python scripts/backup_dss_data.py --label pre-v12
  python scripts/backup_dss_data.py --verify backups/dss-backup-...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.ops.backup import create_backup, verify_backup


def main() -> int:
    parser = argparse.ArgumentParser(description="DSS 数据备份")
    parser.add_argument("--label", default=None, help="备份标签")
    parser.add_argument("--dest", default=None, help="备份根目录（默认项目下 backups/）")
    parser.add_argument("--verify", default=None, help="校验指定备份目录")
    args = parser.parse_args()

    if args.verify:
        ok, errors = verify_backup(Path(args.verify))
        if ok:
            print(f"✅ 备份校验通过: {args.verify}")
            return 0
        print(f"❌ 备份校验失败: {args.verify}")
        for err in errors:
            print(f"  - {err}")
        return 1

    manifest = create_backup(
        project_root=_PROJECT_ROOT,
        dest_root=Path(args.dest) if args.dest else None,
        label=args.label,
    )
    print(json.dumps({
        "backup_dir": manifest["backup_dir"],
        "file_count": manifest["file_count"],
        "total_bytes": manifest["total_bytes"],
        "missing_sources": manifest["missing_sources"],
    }, ensure_ascii=False, indent=2))

    ok, errors = verify_backup(Path(manifest["backup_dir"]))
    if not ok:
        print("❌ 备份后校验失败")
        for err in errors:
            print(f"  - {err}")
        return 1
    print("✅ 备份后校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
