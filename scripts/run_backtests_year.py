#!/usr/bin/env python3
"""跑指定年份的三个策略回测。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--year", type=int, required=True)
args = parser.parse_args()

for strategy in ("momentum-daily-v1", "trend-pullback-v1", "oversold-reversal-v1"):
    cmd = [
        sys.executable, str(ROOT / "scripts" / "run_strategy_backtest.py"),
        "--strategy", strategy,
        "--start", f"{args.year}0101",
        "--end", f"{args.year}1231",
    ]
    print("RUN", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=False)
