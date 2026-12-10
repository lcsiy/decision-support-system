#!/usr/bin/env python3
"""跑 2022–2025 三个 v2 策略年度回测。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for strategy in ("momentum-daily-v2", "trend-pullback-v2", "oversold-reversal-v2"):
    for year in (2022, 2023, 2024, 2025):
        cmd = [
            sys.executable, str(ROOT / "scripts" / "run_strategy_backtest.py"),
            "--strategy", strategy,
            "--start", f"{year}0101",
            "--end", f"{year}1231",
        ]
        print("RUN", " ".join(cmd), flush=True)
        subprocess.run(cmd, cwd=str(ROOT), check=False)
