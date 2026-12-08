from dss.application.shadow import compare_day, build_report, write_report
from dss.domain.models import Signal, SignalAction, StrategyReview


def legacy():
    return {
        "date": "20260105",
        "new_picks": [{"ts_code": "000001.SZ", "entry_price": 10.0, "stop_loss": 9.5}],
        "pool_review": {"sell_decisions": [{"ts_code": "000002.SZ", "exit_price": 9.8, "reason": "RULE_STOP_LOSS"}]},
    }


def platform_signals(codes):
    return [
        Signal(strategy_id="momentum-daily-v1", ts_code=c, action=SignalAction.BUY, as_of="20260105")
        for c in codes
    ]


def platform_reviews(codes):
    return [
        StrategyReview(strategy_id="momentum-daily-v1", ts_code=c, as_of="20260105", action=SignalAction.SELL)
        for c in codes
    ]


def test_shadow_agreement_and_diffs():
    same = compare_day("20260105", legacy(), platform_signals(["000001.SZ"]), platform_reviews(["000002.SZ"]))
    assert same.buy_agreement == 1.0
    assert same.sell_agreement == 1.0

    diff = compare_day("20260106", legacy(), platform_signals(["000003.SZ"]), platform_reviews([]))
    assert diff.buy_missing == ("000001.SZ",)
    assert diff.buy_extra == ("000003.SZ",)
    assert diff.sell_missing == ("000002.SZ",)
    assert diff.buy_agreement == 0.0

    report = build_report([same, diff])
    assert "Shadow 对照报告" in report
    assert "50.00%" in report
    assert "000003.SZ" in report
    assert "FAIL" in report


def test_shadow_report_written(tmp_path):
    day = compare_day("20260105", legacy(), platform_signals(["000001.SZ"]), platform_reviews(["000002.SZ"]))
    path = write_report([day], tmp_path / "shadow.md")
    assert path.exists()
    assert "20260105" in path.read_text(encoding="utf-8")
