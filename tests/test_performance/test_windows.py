from datetime import date, timedelta
import pytest

from dss.performance.windows import period, rolling_report


def points(count=121, step=-100., release="a"):
    days = []
    for i in range(1, count+1):
        key = "alpha@" + release
        days.append(dict(date=(date(2025,1,1)+timedelta(days=i)).strftime("%Y%m%d"),
                         previous_day=days[-1]["date"] if days else None, kind="paper_1430",
                         run_id=release, initial=100000, equity=100000+i*step,
                         blocked=False, benchmark=4000+i, groups={key:dict(
                             strategy_id="alpha", version="1", run_id=release,
                             exposure=0 if i % 4 == 0 else 50000,
                             realized=i*step, floating=0, net_pnl=i*step,
                             fees=10, slippage=3, orders=2, trades=[[step, step/100.]])}))
    return days


def test_period_previous_close_and_benchmark():
    rows = points()
    report = rolling_report(rows)
    r = report["windows"]["20"]["total"]
    assert r["days"] == 20 and r["count"] == 20 and r["net_pnl"] == -2000
    assert r["held_days"] == 15 and r["longest_flat"] == 1
    assert r["total_costs"] == 260 and r["gross_pnl"] == -1740
    assert r["return_pct"] == pytest.approx(-2000/89900*100, abs=.0001)
    assert r["benchmark_pct"] == pytest.approx(20/4101*100, abs=.0001)
    assert r["excess_pct"] == pytest.approx(r["return_pct"]-r["benchmark_pct"], abs=.0002)
    assert r["small_sample"] and r["profit_factor"] == 0
    assert report["windows"]["120"]["total"]["count"] == 120
    assert report["windows"]["all"]["total"]["count"] == 121
    assert report["windows"]["20"]["groups"]["alpha@a"]["net_pnl"] == r["net_pnl"]


def test_short_series_or_missing_benchmark_does_not_look_complete():
    rows = points(14)
    rows[-1]["benchmark"] = None
    rows.pop(3)
    summary = period(rows, 20)
    assert summary["total"]["benchmark_pct"] is None
    assert summary["total"]["excess_pct"] is None
    assert not summary["complete"] and summary["gaps"]
    assert rolling_report([])["windows"] == {}


def test_account_day_and_exit_trade_are_different():
    rows = points(2)
    g = rows[-1]["groups"]["alpha@a"]
    g.update(realized=-100., floating=-100., trades=[])
    stats = period(rows, 1)["total"]
    assert stats["count"] == 0 and stats["win_rate"] is None
    assert stats["realized_pnl"] == 0 and stats["unrealized_change"] == -100


def test_deviation_only_for_matching_prior_reference_and_complete_samples():
    from dss.performance.monitor import monitor
    paper = points()
    other = rolling_report(points(step=50))
    reference = dict(run_id="a", cutoff="20241231", created="20250101", windows=other["windows"])
    result = monitor(paper, "20250502", reference)
    assert result["forward"]["days"] == 60
    for stamp, valid in (("20250102142959", True), ("20250102143001", False)):
        m = monitor(paper, "20250502", {**reference, "registered_at": stamp})
        assert m["forward"]["registered_before_start"] is valid
    assert result["forward"]["end"] == paper[59]["date"]
    assert result["forward"]["out_of_sample_positive"] is False
    assert monitor(paper[:59], "20250502", reference)["forward"]["out_of_sample_positive"] is None
    assert result["deviations"]["20"]["return_pct"] < 0
    assert any("偏差" in w for w in result["warnings"])
    assert result["deviation_alerts"]
    first = monitor(paper[:1], paper[0]["date"], dict(reference, market_gaps=["gap"]))
    assert any("偏差" in w for w in first["warnings"]) and not first["deviation_alerts"]
    assert any("走弱" in w for w in result["warnings"])
    for mismatch in (dict(run_id="b"), dict(cutoff="20250503"), dict(created="20250503")):
        assert not monitor(paper, "20250502", {**reference, **mismatch})["deviations"]
    assert not monitor(paper[:19], "20250502", reference)["deviations"]
    paper[-1]["run_id"] = "b"
    assert not monitor(paper, "20250502", reference)["deviations"]


def test_first_day_loss_counts_as_drawdown_and_zero_supervision_is_not_success():
    assert period(points(1, -10000))["total"]["max_drawdown_pct"] == -10
    assert period(points(1, 10000))["total"]["max_drawdown_pct"] == 0
    old = points(2)
    old[-1]["outside_session"] = True
    assert not period(old)["complete"]


def test_upgrade_does_not_permanently_taint_forward_sample():
    from dss.performance.monitor import monitor
    data = points(65)
    old = dict(data[0]["groups"]["alpha@a"], run_id="old", net_pnl=0, realized=0,
               trades=[], exposure=1000, fees=0, slippage=0, orders=0)
    data[0]["groups"]["alpha@old"] = old
    data[1]["groups"]["alpha@old"] = dict(old, exposure=0, orders=1)
    baseline = dict(run_id="a", cutoff="20241231", created="20250101", windows={})
    start = monitor(data[:2], data[1]["date"], baseline)["forward"]
    assert start["days"] == 0 and start["mixed"]
    end = monitor(data, data[-1]["date"], baseline)["forward"]
    assert end["transition_days"] == 2 and end["days"] == 60
    assert end["sample_start"] == data[2]["date"] and end["end"] == data[61]["date"]
    assert end["registered_before_start"] and not end["mixed"]
    assert end["metrics"]["net_pnl"] == -6000
