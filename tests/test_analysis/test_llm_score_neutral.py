from types import SimpleNamespace

from dss.analysis_engine.cross_section import normalize_scores, rank_candidates
from dss.llm_analyst.buy_side import _compute_buy_score
from dss.llm_analyst.swing_analyst import _combined_score


def agent(verdict="BUY", confidence=0.9, trend_quality="STRONG", sentiment="POSITIVE"):
    return SimpleNamespace(
        verdict=verdict,
        confidence=confidence,
        raw_output={"trend_quality": trend_quality, "sentiment": sentiment},
    )


def test_buy_side_score_ignores_llm():
    for verdict in ("BUY", "HOLD", "SKIP"):
        assert _compute_buy_score(80.0, agent(verdict=verdict), agent(), agent()) == 80.0


def test_legacy_combined_score_ignores_llm():
    assert _combined_score(80.0, {"verdict": "BUY", "confidence": 0.95}) == 80.0
    assert _combined_score(80.0, {"verdict": "SKIP", "confidence": 0.5}) == 80.0


def test_cross_section_ranking_ignores_llm_fields():
    rows = [
        {"ts_code": "A", "trend": 90, "momentum": 90, "volume": 90, "risk": 90, "market_env": 50,
         "llm_verdict": "SKIP", "llm_combined_score": 10},
        {"ts_code": "B", "trend": 10, "momentum": 10, "volume": 10, "risk": 10, "market_env": 50,
         "llm_verdict": "BUY", "llm_combined_score": 99},
    ]
    ranked = rank_candidates(normalize_scores(rows))
    assert [r["ts_code"] for r in ranked] == ["A", "B"]
