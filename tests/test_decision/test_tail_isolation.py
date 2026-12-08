from dss.analysis_engine.opening_prediction import OpeningPredictor
from dss.decision_core.trading_plan import TradingPlanGenerator


def test_high_open_probability_is_not_a_gate():
    generator = TradingPlanGenerator()
    plan = generator.generate(
        ts_code="000001.SZ", name="平安银行", current_price=10.0,
        daily_change_pct=2.0, comprehensive_score=80,
        next_day_prediction={"high_open_probability": 0},
        risk_assessment={"risk_level": "low"},
    )
    assert plan["recommendation"] == "强烈建议"
    assert plan["probability_note"]
    assert plan["research_only"] is True

    plan_low = generator.generate(
        ts_code="000001.SZ", name="平安银行", current_price=10.0,
        daily_change_pct=2.0, comprehensive_score=50,
        next_day_prediction={"high_open_probability": 100},
        risk_assessment={"risk_level": "low"},
    )
    assert plan_low["recommendation"] == "不建议"


def test_opening_prediction_marks_uncalibrated():
    pred = OpeningPredictor().predict(
        current_price=10.0, daily_change_pct=5.0,
        momentum_score=90, sentiment_score=90,
        momentum_details={"minute_data_available": False},
    )
    assert pred["calibrated"] is False
    assert "未校准" in pred["probability_note"]
