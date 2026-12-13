"""对照同一市场区间的资金分配、选股和税费，输出组合及子策略归因。"""
import argparse
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dss.backtest.replay import Replay
from dss.performance.trials import record_scenario
from scripts.replay_portfolio import run
from scripts.summarize_replay import summarize, write_results


WINDOWS = {
    "dev": ("20220505", "20261204"),
    "holdout": ("20200101", "20201231"),
    "extended": ("20210101", "20220504"),
}


def scenarios(dest):
    config = ROOT / "config"
    old = json.loads((config / "strategies_short_v1.json").read_text())
    new = json.loads((config / "strategies_active.json").read_text())
    groups = {}

    def add(name, data):
        path = dest / f"manifest_{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        groups[name] = Replay(observe_pause=True, manifest_path=path)

    add("old", old)
    weights = {"adaptive-quiet-v1": 0.70, "reversal-lowliq-v1": 0.30}
    for item in old["strategies"]:
        if item["enabled"]:
            item["config"].update(allocation="active-short", risk_per_trade_pct=0.008,
                                  capital_weight=weights[item["strategy_id"]])
    add("sized", old)
    add("new", new)
    switch = json.loads((config / "strategies.json").read_text())
    add("switch", switch)
    for name in ("old", "new", "switch"):
        groups[name + "_tax"] = replace(groups[name], historical_fees=True)
        groups[name + "_pause"] = replace(groups[name], observe_pause=False)
    groups["switch_sticky"] = replace(groups["switch_pause"], sticky_pause=True)
    groups["switch_tax_pause"] = replace(groups["switch_pause"], historical_fees=True)
    groups["sized_pause"] = replace(groups["sized"], observe_pause=False)
    # 第一轮淘汰的组合只在开发期及扩展期重放，避免用留出集再次选参。
    new["strategies"][0]["enabled"] = False
    size = new["strategies"][1]
    size["config"].update(capital_weight=1.0, max_positions=3)
    add("core", new)
    size["config"]["max_positions"] = 5
    add("full", new)
    pair = json.loads((config / "strategies_active.json").read_text())
    quiet = pair["strategies"][0]
    pullback = dict(quiet, strategy_id="guarded-pullback-v1", sleeve_id="guarded-pullback-v1",
                    class_path="dss.strategies.short_rotation:GuardedPullback")
    quiet["enabled"] = False
    pair["strategies"].insert(0, pullback)
    add("pair", pair)
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--windows", nargs="+", choices=WINDOWS, default=list(WINDOWS))
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--review", action="store_true", help="复核四组组合及自动恢复、旧暂停与历史费率")
    options.add_argument("--research", action="store_true", help="一并重放被淘汰的开发期方案")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    dest = args.out or Path(tempfile.mkdtemp(prefix="dss-active-"))
    if dest.exists() and any(dest.iterdir()):
        parser.error("请指定空目录，防止混用账本")
    dest.mkdir(exist_ok=True, parents=True)
    print(dest, flush=True)
    output = ([], [], [])
    groups = scenarios(dest)
    for window in args.windows:
        directory = dest / window
        selected = {k: v for k, v in groups.items()
                    if k not in {"switch_sticky", "switch_tax_pause", "sized_pause"}
                    and (k.split("_")[0] in {"old", "sized", "switch"}
                         or (args.research and window != "holdout"))}
        if args.review:
            selected = {name: groups[name] for name in (
                "old", "sized", "new", "switch", "old_pause", "sized_pause",
                "new_pause", "switch_pause", "switch_sticky", "switch_tax_pause")}
        run(*WINDOWS[window], 120, 100_000, directory, selected)
        for name in selected:
            offset = len(output[0])
            summarize(directory / name, name, 100_000, *output)
            record_scenario(ROOT/"data/validation", name, window, selected[name], output[0][offset:])
        write_results(dest, output)


if __name__ == "__main__":
    main()
