import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = (
    "dss.adapters",
    "dss.data_layer.tushare_client",
    "dss.data_layer.tushare_vendor",
    "dss.ledger",
    "tushare",
    "sqlite3",
)


def imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("package", ["dss/domain", "dss/application"])
def test_core_packages_do_not_import_infrastructure(package):
    violations = []
    for path in (ROOT / package).rglob("*.py"):
        for module in imports(path):
            if any(module == bad or module.startswith(bad + ".") for bad in FORBIDDEN):
                violations.append(f"{path.relative_to(ROOT)} -> {module}")
    assert violations == []


def test_domain_has_no_third_party_imports():
    allowed_stdlib = {
        "__future__", "dataclasses", "enum", "re", "typing", "math", "datetime",
        "decimal", "collections",
    }
    violations = []
    for path in (ROOT / "dss/domain").rglob("*.py"):
        for module in imports(path):
            root = module.split(".")[0]
            if root not in allowed_stdlib and not module.startswith("dss.domain"):
                violations.append(f"{path.relative_to(ROOT)} -> {module}")
    assert violations == []
