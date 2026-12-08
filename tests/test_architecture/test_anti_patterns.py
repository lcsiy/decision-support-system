import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_strategies_do_not_import_infrastructure_or_branch_on_backtest():
    forbidden = ("dss.adapters", "dss.data_layer.tushare", "tushare", "sqlite3", "dss.ledger")
    violations = []
    for path in (ROOT / "dss/strategies").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "if backtest" in text or "if is_backtest" in text:
            violations.append(f"{path.relative_to(ROOT)}: backtest branch")
        for module in _imports(path):
            if any(module == bad or module.startswith(bad + ".") for bad in forbidden):
                violations.append(f"{path.relative_to(ROOT)} -> {module}")
    assert violations == []


def test_application_does_not_import_broker_adapters():
    forbidden = ("dss.adapters", "tushare", "sqlite3")
    violations = []
    for path in (ROOT / "dss/application").rglob("*.py"):
        for module in _imports(path):
            if any(module == bad or module.startswith(bad + ".") for bad in forbidden):
                violations.append(f"{path.relative_to(ROOT)} -> {module}")
    assert violations == []
