import importlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_new_package_layout_exists():
    for package in ("domain", "ports", "kernel", "adapters", "application"):
        assert (ROOT / "dss" / package / "__init__.py").exists(), package


def test_legacy_entrypoints_still_import():
    for module in (
        "dss.swing_cli",
        "dss.interface_layer.swing_orchestrator",
        "dss.interface_layer.tail_analysis",
        "dss.ledger.execution",
    ):
        assert importlib.import_module(module) is not None
