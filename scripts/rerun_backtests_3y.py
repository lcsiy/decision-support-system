#!/usr/bin/env python3
"""重跑 2023–2025 三个策略年度回测，补齐 MFE/MAE 与 trade_pnls。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

for strategy in ("momentum-daily-v1", "trend-pullback-v1", "oversold-reversal-v1"):
    for year in (2023, 2024, 2025):
        cmd = [
            sys.executable, str(ROOT / "scripts" / "run_strategy_backtest.py"),
            "--strategy", strategy,
            "--start", f"{year}0101",
            "--end", f"{year}1231",
        ]
        print("RUN", " ".join(cmd), flush=True)
        subprocess.run(cmd, cwd=str(ROOT), check=False)
