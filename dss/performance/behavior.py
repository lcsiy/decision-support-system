"""用启用的规则及其本地静态依赖划分验证期。原始源码身份另存。"""
import ast
from functools import lru_cache
from importlib.util import resolve_name
from pathlib import Path

from dss.kernel.config import config_hash

ROOT = Path(__file__).resolve().parents[2]
# 这些观察端只读交易结果。动态加载的策略由生效清单单独解析。
OBSERVERS = {"dss.performance.identity", "dss.performance.observations",
             "dss.governance.monitoring"}
ALLOCATION = {"capital_weight", "max_positions", "allocation", "risk_per_trade_pct",
              "max_round_trip_pct"}
SIGNALS = (("dss.adapters.platform_market_data", "PlatformMarketDataAdapter"),
           ("dss.application.use_cases", "GenerateSignals"),
           ("dss.application.use_cases", "ReviewPositions"),
           ("dss.application.regime_service", "strategy_decisions"))


@lru_cache(maxsize=512)
def _module(path, stamp, size):
    tree = ast.parse(path.read_bytes())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                node.body.pop(0)
    return tree.body


def _imports(node, package):
    for item in ast.walk(node):
        if isinstance(item, ast.ImportFrom):
            module = resolve_name("." * item.level + (item.module or ""), package)
            for alias in item.names:
                yield module, alias.name
        elif isinstance(item, ast.Import):
            for alias in item.names:
                yield alias.name, "*"


def dependencies(root, entries):
    """沿名称引用追踪共享函数、继承和本地导入。模块级副作用保守纳入。"""
    pending = list(entries)
    visited = set()
    nodes = {}
    while pending:
        module, name = pending.pop()
        if (module, name) in visited or module in OBSERVERS or not module.startswith("dss."):
            continue
        visited.add((module, name))
        path = root.joinpath(*module.split(".")).with_suffix(".py")
        if not path.is_file():
            submodule = root.joinpath(*module.split("."), name).with_suffix(".py")
            if submodule.is_file():
                pending.append((module+"."+name, "*"))
            path = path.with_name(path.stem)/"__init__.py"
            if not path.is_file():
                continue
        stat = path.stat()
        body = _module(path, stat.st_mtime_ns, stat.st_size)
        symbols = {}
        for i, node in enumerate(body):
            if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and (
                    getattr(node.test.left, "id", None) == "__name__"):
                continue
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                keys = [a.asname or a.name.split(".")[0] for a in node.names]
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                keys = [node.name]
            else:
                keys = ["*"]
            for key in keys:
                symbols.setdefault(key, set()).add(i)
        selected = set()
        todo = set(range(len(body))) if name == "*" else symbols.get(name, set()) | symbols.get("*", set())
        while todo:
            i = todo.pop()
            if i in selected:
                continue
            selected.add(i)
            node = body[i]
            if isinstance(node, ast.ImportFrom) and node.module in OBSERVERS:
                continue
            if module == "dss.platform_cli" and getattr(node, "name", "") == "_render_daily_markdown":
                continue
            nodes.setdefault(module, {})[i] = ast.dump(node)
            for ref in ast.walk(node):
                if isinstance(ref, ast.Name) and isinstance(ref.ctx, ast.Load):
                    todo.update(symbols.get(ref.id, set()) - selected)
            package = module if path.name == "__init__.py" else module.rpartition(".")[0]
            pending.extend(_imports(node, package))
    return {m: config_hash([items[k] for k in sorted(items)]) for m, items in nodes.items()}


def validation_identity(data, root=ROOT):
    active = [s for s in data["strategies"] if s["strategy_id"] in data["enabled"]]
    strategy_ids = {}
    shared = dependencies(root, SIGNALS)
    for strategy in active:
        sid = strategy["strategy_id"]
        module, name = strategy["class_path"].replace(":", ".").rsplit(".", 1)
        params = {k: v for k, v in strategy["config"].items() if k not in ALLOCATION}
        code = dependencies(root, [(module, name)])
        strategy_ids[sid] = config_hash([dict(strategy, config=params, config_digest=None), shared, code or data["code"]])
    # 自定义回放注册表可能与清单完全无关，不能沿用日常验证身份。
    if "overrides" in data or set(strategy_ids) != set(data["enabled"]):
        strategy_ids = {sid: config_hash([data, sid]) for sid in data["enabled"]}
    execution = dependencies(root, [("dss.platform_cli", "run_platform_daily")])
    components = {
        "信号与行情": config_hash(shared),
        "策略规则": config_hash(strategy_ids),
        "启用顺序与资金配置": config_hash(active),
        "组合执行": config_hash(execution),
        "费用": config_hash([data["fees"], data["historical_fees"]]),
        "本金与风险": config_hash([data["initial"], data["risk"], data.get("max_positions")]),
    }
    return dict(portfolio=config_hash(components), strategies=strategy_ids, components=components)
