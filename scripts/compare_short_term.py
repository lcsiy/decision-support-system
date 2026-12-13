"""按 10 万元独立账户比较持续交易，账户暂停仅记录在隔离回放内。"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dss.backtest.replay import Replay
from dss.performance.trials import record_scenario
from scripts.replay_portfolio import run
from scripts.summarize_replay import summarize, write_results


WINDOWS = {
    "2022": ("20220505", "20221231", 120),
    "2023": ("20230101", "20231231", 120),
    "2024": ("20240101", "20241231", 120),
    "2025": ("20250101", "20251231", 120),
    "jan": ("20260101", "20260205", 120),
    "middle": ("20260206", "20260831", 120),
    "autumn": ("20260901", "20261204", 92),
    "long": ("20220505", "20261204", 120),
    "ytd": ("20260101", "20261204", 120),
}


def scenarios(dest):
    config = ROOT / "config"
    baseline = json.loads((config / "strategies_p0.json").read_text())
    current = json.loads((config / "strategies_short_v1.json").read_text())
    groups = {}

    def add(name, data):
        path = dest / f"manifest_{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        groups[name] = Replay(observe_pause=True, manifest_path=path)

    add("p0", baseline)
    for item in baseline["strategies"]:
        if item["enabled"]:
            item["config"]["max_round_trip_pct"] = 0.30
    add("sizing", baseline)
    add("frozen", json.loads((config / "strategies_rotation.json").read_text()))
    add("combined", current)
    for item in current["strategies"]:
        item["enabled"] = item["strategy_id"] in {"adaptive-quiet-v1", "adaptive-pullback-v1"}
    add("adaptive", current)
    for item in current["strategies"]:
        item["enabled"] = item["strategy_id"] == "adaptive-quiet-v1"
    add("single", current)
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", nargs="+", choices=list(WINDOWS), default=["2025", "autumn"])
    parser.add_argument("--scenarios", nargs="+", choices=["p0", "sizing", "frozen", "adaptive", "single", "combined"])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    dest = args.out or Path(tempfile.mkdtemp(prefix="dss-compare-"))
    if dest.exists() and any(dest.iterdir()):
        parser.error("请指定新的输出目录，避免混入已有回放")
    dest.mkdir(exist_ok=True, parents=True)
    print(dest, flush=True)
    groups = scenarios(dest)
    if args.scenarios:
        groups = {name: groups[name] for name in args.scenarios}
    output = ([], [], [])
    for window in args.windows:
        directory = dest / window
        run(*WINDOWS[window], 100_000, directory, groups)
        for name in groups:
            offset = len(output[0])
            summarize(directory / name, name, 100_000, *output)
            record_scenario(ROOT/"data/validation", name, window, groups[name], output[0][offset:])
        write_results(dest, output)


if __name__ == "__main__":
    main()
