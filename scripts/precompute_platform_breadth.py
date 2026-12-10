#!/usr/bin/env python3
"""3 年宽度/日线批量预计算（断点续跑、失败分段记录）。

默认只跑 --limit 个交易日做 dry run；确认后再全量。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.config import Config
from dss.data_layer.batch_client import TushareBatchClient


def main() -> int:
    parser = argparse.ArgumentParser(description="预计算全市场宽度到本地仓")
    parser.add_argument("--start", default="20230101")
    parser.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--limit", type=int, default=5, help="dry run 天数；0=全量")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = TushareBatchClient()
    result = client.precompute_breadth(
        args.start, args.end, force=args.force, limit=args.limit or None,
    )
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": args.start,
        "end": args.end,
        "limit": args.limit,
        "warehouse": str(Config.DATA_DIR / "warehouse" / "market.db"),
        **result,
    }
    out_dir = _PROJECT_ROOT / "data" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"breadth_precompute_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"WROTE {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
