#!/usr/bin/env python3
"""把旧 swing_pool.json 导入 SQLite 账本（幂等）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.config import Config
from dss.ledger.db import init_db
from dss.ledger.legacy_import import import_from_file


def main() -> int:
    parser = argparse.ArgumentParser(description="导入 legacy 交易到账本")
    parser.add_argument("--db", default=Config.DB_PATH, help="SQLite 路径")
    parser.add_argument("--pool", default=str(_PROJECT_ROOT / "data" / "swing" / "swing_pool.json"))
    parser.add_argument("--daily-dir", default=str(_PROJECT_ROOT / "data" / "swing" / "daily"))
    parser.add_argument(
        "--allow-migrate", action="store_true",
        help="显式允许 v2 -> v3 schema 迁移（必须先备份）",
    )
    args = parser.parse_args()
    if args.allow_migrate:
        os.environ["DSS_ALLOW_SCHEMA_MIGRATION"] = "1"

    conn = init_db(args.db)
    stats = import_from_file(conn, Path(args.pool), Path(args.daily_dir))
    conn.close()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
