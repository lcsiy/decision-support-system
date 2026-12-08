import pandas as pd
import pytest

from dss.interface_layer.swing_orchestrator import SwingOrchestrator


class FakeTushare:
    def __init__(self):
        self.calls = 0

    def stock_basic(self):
        return pd.DataFrame({"ts_code": [f"000{i:03d}.SZ" for i in range(1200)]})

    def batch_fetch_realtime(self, codes):
        self.calls += 1
        return {
            code: {"price": 9.0 if i % 3 == 0 else 11.0, "pre_close": 10.0}
            for i, code in enumerate(codes)
        }


def test_realtime_breadth_uses_full_market_and_caches():
    obj = SwingOrchestrator.__new__(SwingOrchestrator)
    fake = FakeTushare()
    obj.tushare = fake
    obj._realtime_quote_cache = {}
    obj._breadth_realtime_cache = {}

    info = obj._realtime_breadth("20261127")
    assert info["coverage"] == 1200
    assert info["up_ratio"] == pytest.approx(2 / 3, abs=0.01)
    assert info["source"] == "realtime"
    assert info["error"] == ""

    again = obj._realtime_breadth("20261127")
    assert again == info
    assert fake.calls == 1
