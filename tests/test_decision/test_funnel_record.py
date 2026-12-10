import json
from pathlib import Path
from types import SimpleNamespace

from dss.optimization_engine.swing_recorder import SwingRecorder


def test_record_daily_analysis_includes_funnel(tmp_path):
    recorder = SwingRecorder(SimpleNamespace(SWING_DAILY_DIR=tmp_path))
    path = recorder.record_daily_analysis(
        trade_date="20261127",
        market_env={"market_score": 30},
        pool_review={"existing": 0, "sell_decisions": [], "hold_checks": []},
        new_picks=[],
        pool_after=[],
        funnel={"data_ok": True, "qualified": 0, "returned": 0, "empty_reason": "no_qualified"},
    )
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["funnel"]["empty_reason"] == "no_qualified"
    assert data["funnel"]["qualified"] == 0
