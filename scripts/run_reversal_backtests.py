#!/usr/bin/env python3
"""跑 reversal-lowliq-v1 2022–2025 年度回测（可指定最大持仓）。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--max-positions", type=int, default=3)
args = parser.parse_args()

for year in (2022, 2023, 2024, 2025):
    cmd = [
        sys.executable, str(ROOT / "scripts" / "run_strategy_backtest.py"),
        "--strategy", "reversal-lowliq-v1",
        "--start", f"{year}0101", "--end", f"{year}1231",
        "--max-positions", str(args.max_positions),
    ]
    print("RUN", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=False)
