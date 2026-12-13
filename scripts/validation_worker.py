"""在指定的隔离源码副本中重放，供 validate_strategy.py 调用。"""
from dataclasses import asdict
import json
from pathlib import Path
import sys


def main():
    # 基线可以是尚未提供绩效验证模块的旧提交，只从该副本导入交易实现。
    root = Path.cwd()
    sys.path.insert(0, str(root))
    from dss.backtest.replay import Replay
    from dss.config import Config
    from dss.ledger.fees import FeeModel
    from scripts.replay_portfolio import run

    plan_file, output = map(Path, sys.argv[1:])
    plan = json.loads(plan_file.read_text())
    Config.DATA_DIR = plan_file.parent
    manifest = root / plan["manifest"]
    groups = {"actual": Replay(manifest_path=manifest)}
    for part, dates in plan["periods"].items():
        run(dates[0], dates[-1], plan["warmup"], plan["initial"], output/part, groups)
    (output/"fees.json").write_text(json.dumps(asdict(FeeModel())))


if __name__ == "__main__":
    main()
