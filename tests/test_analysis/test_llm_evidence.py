import pandas as pd
import pytest

from dss.analysis_engine.cross_section import select_buy_candidates
from dss.llm_analyst.buy_side import analyze_candidate
from dss.llm_analyst.governance import EvidenceBundle, EvidenceError, validate_annotation


def test_analyze_candidate_without_ohlcv_is_rejected():
    result = analyze_candidate("000001.SZ", ohlcv_df=None, market_env={"regime": "range"})
    assert result["evidence_rejected"] is True
    assert result["trader"]["verdict"] == "SKIP"


def test_validate_annotation_requires_evidence():
    empty = EvidenceBundle(ts_code="000001.SZ", ohlcv_df=None, current_price=None, regime=None)
    with pytest.raises(EvidenceError):
        validate_annotation({"verdict": "BUY"}, empty)

    df = pd.DataFrame({"close": [1.0] * 20, "trade_date": [f"202601{i:02d}" for i in range(1, 21)]})
    complete = EvidenceBundle(ts_code="000001.SZ", ohlcv_df=df, current_price=1.0, regime="range")
    assert validate_annotation({"verdict": "RISK"}, complete)["verdict"] == "RISK"


def test_select_buy_candidates_rules_first():
    rows = [
        {"ts_code": "A", "composite_cs": 80, "llm_verdict": "SKIP"},
        {"ts_code": "B", "composite_cs": 50, "llm_verdict": "BUY"},
    ]
    assert [r["ts_code"] for r in select_buy_candidates(rows, llm_enabled=False, min_score=60)] == ["A"]
    assert [r["ts_code"] for r in select_buy_candidates(rows, llm_enabled=True, min_score=60)] == ["B"]
